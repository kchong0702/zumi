use std::{
    sync::{Arc, atomic::Ordering},
    time::Duration,
};

use opentelemetry::{global, trace::TracerProvider};
use opentelemetry_sdk::{propagation::TraceContextPropagator, trace::SdkTracerProvider};
use reqwest::{Method, StatusCode};
use serde_json::{Value, json};
use tracing_subscriber::layer::SubscriberExt;
use uuid::Uuid;
use zumi_api::db;

use crate::common::{self, FakeHarness, FakeKeycloak};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const MY_THREAD: Uuid = Uuid::from_u128(10);
const THEIR_THREAD: Uuid = Uuid::from_u128(20);

fn thread(id: Uuid, kind: &str, subject: Option<&str>) -> Value {
    json!({ "id": id, "kind": kind, "subject": subject, "createdAt": "2026-12-10T01:00:00.5Z" })
}

fn message(role: &str, content: &str) -> Value {
    json!({
        "id": Uuid::new_v4(),
        "runId": "run-1",
        "role": role,
        "content": content,
        "scheduled": false,
        "createdAt": "2026-12-10T01:00:01.25Z",
    })
}

struct Env {
    keycloak: Arc<FakeKeycloak>,
    harness: Arc<FakeHarness>,
    address: String,
}

impl Env {
    async fn serve(harness: Arc<FakeHarness>, harness_url: String) -> Self {
        let keycloak = FakeKeycloak::start().await;

        let config = common::config(
            &keycloak,
            &harness_url,
            common::search("http://127.0.0.1:9"),
        );

        let unused = db::connect(
            "postgresql://localhost/unused".parse().unwrap(),
            "zumi_api",
            Duration::from_secs(1),
        );

        let router = common::router(config, unused.clone()).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        Self {
            keycloak,
            harness,
            address,
        }
    }

    async fn start() -> Self {
        let harness = FakeHarness::start(
            vec![
                (ME, thread(MY_THREAD, "general", None)),
                (ME, thread(Uuid::from_u128(11), "note", Some("ai"))),
                (SOMEONE_ELSE, thread(THEIR_THREAD, "general", None)),
            ],
            vec![message("user", "Hi"), message("assistant", "Hello")],
        )
        .await;

        let url = harness.url.clone();

        Self::serve(harness, url).await
    }

    async fn get_with(&self, path: &str, authorization: Option<&str>) -> (StatusCode, Value) {
        let mut request = reqwest::Client::new().get(format!("http://{}{path}", self.address));

        if let Some(authorization) = authorization {
            request = request.header("authorization", authorization);
        }

        let response = request.send().await.unwrap();
        let status = response.status();
        let text = response.text().await.unwrap();

        (status, serde_json::from_str(&text).unwrap_or(Value::Null))
    }

    async fn get(&self, path: &str) -> (StatusCode, Value) {
        let token = self.keycloak.app_token(ME, |_| {});

        self.get_with(path, Some(&format!("Bearer {token}"))).await
    }

    async fn send_with(
        &self,
        method: Method,
        path: &str,
        body: &str,
        authorization: Option<&str>,
    ) -> (StatusCode, Value) {
        let mut request = reqwest::Client::new()
            .request(method, format!("http://{}{path}", self.address))
            .header("content-type", "application/json")
            .body(body.to_owned());

        if let Some(authorization) = authorization {
            request = request.header("authorization", authorization);
        }

        let response = request.send().await.unwrap();
        let status = response.status();
        let text = response.text().await.unwrap();

        (status, serde_json::from_str(&text).unwrap_or(Value::Null))
    }

    async fn put(&self, path: &str, body: &str) -> (StatusCode, Value) {
        let token = self.keycloak.app_token(ME, |_| {});

        self.send_with(Method::PUT, path, body, Some(&format!("Bearer {token}")))
            .await
    }

    async fn post(&self, path: &str, body: &str) -> (StatusCode, Value) {
        let token = self.keycloak.app_token(ME, |_| {});

        self.send_with(Method::POST, path, body, Some(&format!("Bearer {token}")))
            .await
    }
}

#[tokio::test]
async fn passes_the_callers_trace_on_to_the_harness() {
    global::set_text_map_propagator(TraceContextPropagator::new());
    let tracer = SdkTracerProvider::builder().build().tracer("test");

    tracing::subscriber::set_global_default(
        tracing_subscriber::registry().with(tracing_opentelemetry::layer().with_tracer(tracer)),
    )
    .unwrap();

    let trace = Uuid::new_v4().simple().to_string();
    let env = Env::start().await;

    reqwest::Client::new()
        .get(format!("http://{}/api/threads", env.address))
        .bearer_auth(env.keycloak.app_token(ME, |_| {}))
        .header("traceparent", format!("00-{trace}-00f067aa0ba902b7-01"))
        .send()
        .await
        .unwrap()
        .error_for_status()
        .unwrap();

    let sent = env.harness.requests()[0].headers["traceparent"].clone();

    assert_eq!(sent.to_str().unwrap().split('-').nth(1), Some(&*trace));
}

#[tokio::test]
async fn lists_the_users_threads_with_a_token_exchanged_for_the_harness() {
    let env = Env::start().await;

    let (status, body) = env
        .get("/api/threads?kind=note&subject=ai&limit=2&offset=1")
        .await;

    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(
        body,
        json!([
            thread(MY_THREAD, "general", None),
            thread(Uuid::from_u128(11), "note", Some("ai")),
        ])
    );

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].path, "/threads");
    assert_eq!(
        requests[0].query.as_deref(),
        Some("kind=note&subject=ai&limit=2&offset=1")
    );

    let claims = &requests[0].claims;

    assert_eq!(
        (&claims["aud"], &claims["azp"], &claims["sub"]),
        (
            &json!("zumi-harness"),
            &json!("zumi-api"),
            &json!(ME.to_string())
        ),
    );
}

#[tokio::test]
async fn lists_threads_of_every_kind_the_harness_has() {
    let threads: Vec<Value> = ["general", "note", "research", "background"]
        .into_iter()
        .zip(10..)
        .map(|(kind, id)| thread(Uuid::from_u128(id), kind, None))
        .collect();

    let harness = FakeHarness::start(
        threads.iter().map(|thread| (ME, thread.clone())).collect(),
        Vec::new(),
    )
    .await;

    let url = harness.url.clone();
    let env = Env::serve(harness, url).await;

    let listed = env.get("/api/threads").await;

    assert_eq!(listed, (StatusCode::OK, json!(threads)));
}

#[tokio::test]
async fn opens_the_users_thread_and_answers_the_same_one_again() {
    let env = Env::start().await;
    let note = r#"{"kind":"note","subject":"Kubernetes"}"#;

    let general = env.post("/api/threads", r#"{"kind":"general"}"#).await;
    let (status, opened) = env.post("/api/threads", note).await;
    let again = env.post("/api/threads", note).await;

    assert_eq!(
        general,
        (StatusCode::OK, thread(MY_THREAD, "general", None))
    );
    assert_eq!(status, StatusCode::OK, "{opened}");
    assert_eq!(
        (&opened["kind"], &opened["subject"]),
        (&json!("note"), &json!("Kubernetes"))
    );
    assert_eq!(again, (StatusCode::OK, opened));

    let requests = env.harness.requests();

    assert_eq!(
        requests
            .iter()
            .map(|request| (request.path.as_str(), request.body.clone().unwrap()))
            .collect::<Vec<_>>(),
        [
            ("/threads", json!({ "kind": "general" })),
            (
                "/threads",
                json!({ "kind": "note", "subject": "Kubernetes" })
            ),
            (
                "/threads",
                json!({ "kind": "note", "subject": "Kubernetes" })
            ),
        ]
    );

    for request in requests {
        assert_eq!(
            (&request.claims["aud"], &request.claims["sub"]),
            (&json!("zumi-harness"), &json!(ME.to_string())),
        );
    }
}

#[tokio::test]
async fn refuses_to_open_a_thread_it_cannot() {
    let env = Env::start().await;
    let general = r#"{"kind":"general"}"#;

    let no_token = env
        .send_with(Method::POST, "/api/threads", general, None)
        .await;

    let unknown_kind = env.post("/api/threads", r#"{"kind":"subject"}"#).await;
    let no_kind = env.post("/api/threads", "{}").await;

    assert!(env.harness.requests().is_empty());

    *env.harness.answer.lock().unwrap() = Some((
        StatusCode::UNPROCESSABLE_ENTITY,
        r#"{"detail":"No agent runs on a general thread"}"#,
    ));

    let theirs = env.post("/api/threads", general).await;
    *env.harness.answer.lock().unwrap() = Some((StatusCode::INTERNAL_SERVER_ERROR, "Traceback"));
    let broken = env.post("/api/threads", general).await;

    assert_eq!(no_token, (StatusCode::UNAUTHORIZED, Value::Null));

    for (name, (status, body), want, code, message) in [
        (
            "an unknown kind",
            unknown_kind,
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
            "The request is not valid.",
        ),
        (
            "no kind",
            no_kind,
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
            "The request is not valid.",
        ),
        (
            "a kind the harness refuses",
            theirs,
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
            "The request is not valid.",
        ),
        (
            "a harness that fails",
            broken,
            StatusCode::BAD_GATEWAY,
            "harness_unavailable",
            "Chat history is unavailable right now. Try again.",
        ),
    ] {
        assert_eq!(status, want, "{name}");
        assert_eq!(body, json!({ "code": code, "message": message }), "{name}");
    }
}

#[tokio::test]
async fn pages_a_threads_messages() {
    let env = Env::start().await;

    let (status, body) = env
        .get(&format!(
            "/api/threads/{MY_THREAD}/messages?before=2026-12-10T01:00:02.5Z&limit=2"
        ))
        .await;

    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(
        body.as_array()
            .unwrap()
            .iter()
            .map(|message| (&message["role"], &message["content"], &message["createdAt"]))
            .collect::<Vec<_>>(),
        [
            (
                &json!("user"),
                &json!("Hi"),
                &json!("2026-12-10T01:00:01.25Z")
            ),
            (
                &json!("assistant"),
                &json!("Hello"),
                &json!("2026-12-10T01:00:01.25Z")
            ),
        ]
    );

    let requests = env.harness.requests();

    assert_eq!(requests[0].path, format!("/threads/{MY_THREAD}/messages"));
    assert_eq!(
        requests[0].query.as_deref(),
        Some("before=2026-12-10T01%3A00%3A02.5Z&limit=2")
    );
}

#[tokio::test]
async fn lists_the_users_deep_research_that_waits_or_runs() {
    let env = Env::start().await;

    let listed = r#"[
        {
            "threadId": "00000000-0000-0000-0000-00000000000a",
            "runId": "00000000-0000-0000-0000-000000000001",
            "status": "awaiting_approval",
            "question": "How do Kamal and ArgoCD compare?",
            "elapsedS": 12.5,
            "steps": [{ "question": "What does Kamal need?", "status": "open" }],
            "round": 0,
            "maxRounds": 3,
            "note": "homelab/kamal.md",
            "interruptId": "plan-1"
        },
        {
            "threadId": "00000000-0000-0000-0000-00000000000b",
            "runId": "00000000-0000-0000-0000-000000000002",
            "status": "running",
            "question": "What is a pod?",
            "elapsedS": 240.0,
            "steps": [
                { "question": "What does it run?", "status": "answered" },
                { "question": "Who wrote it?", "status": "not_found" }
            ],
            "round": 2,
            "maxRounds": 3,
            "note": null,
            "interruptId": null
        },
        {
            "threadId": "00000000-0000-0000-0000-00000000000c",
            "runId": "00000000-0000-0000-0000-000000000003",
            "status": "pending",
            "question": "What is NATS?",
            "elapsedS": 1.0,
            "steps": null,
            "round": null,
            "maxRounds": null,
            "note": null,
            "interruptId": null
        }
    ]"#;

    *env.harness.answer.lock().unwrap() = Some((StatusCode::OK, listed));

    let (status, body) = env.get("/api/deep-research").await;

    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(body, serde_json::from_str::<Value>(listed).unwrap());

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(
        (requests[0].path.as_str(), requests[0].query.as_deref()),
        ("/deep-research", None)
    );
    assert_eq!(
        (&requests[0].claims["aud"], &requests[0].claims["sub"]),
        (&json!("zumi-harness"), &json!(ME.to_string())),
    );
}

#[tokio::test]
async fn refuses_to_list_deep_research_it_cannot() {
    let env = Env::start().await;

    let (no_token, _) = env.get_with("/api/deep-research", None).await;

    assert!(env.harness.requests().is_empty());

    *env.harness.answer.lock().unwrap() = Some((StatusCode::INTERNAL_SERVER_ERROR, "Traceback"));
    let broken = env.get("/api/deep-research").await;

    assert_eq!(no_token, StatusCode::UNAUTHORIZED);
    assert_eq!(
        broken,
        (
            StatusCode::BAD_GATEWAY,
            json!({
                "code": "research_not_loaded",
                "message": "Unable to load your research right now. Try again.",
            })
        )
    );
}

#[tokio::test]
async fn sends_no_query_the_app_did_not() {
    let env = Env::start().await;

    env.get("/api/threads").await;

    env.get(&format!("/api/threads/{MY_THREAD}/messages")).await;

    let queries: Vec<_> = env
        .harness
        .requests()
        .into_iter()
        .map(|request| (request.path, request.query))
        .collect();

    assert_eq!(
        queries,
        [
            ("/threads".to_owned(), None),
            (format!("/threads/{MY_THREAD}/messages"), None),
        ]
    );
}

#[tokio::test]
async fn refuses_a_request_without_a_valid_app_token() {
    let env = Env::start().await;

    let expired = env.keycloak.app_token(ME, |claims| {
        claims["exp"] = json!(1);
        claims["iat"] = json!(0);
    });

    let for_another_service = env
        .keycloak
        .app_token(ME, |claims| claims["aud"] = json!("zumi-channel"));

    let not_a_user = env
        .keycloak
        .app_token(ME, |claims| claims["sub"] = json!("not-a-uuid"));

    let invalid = json!({ "error": "invalid_token" });

    let cases = [
        ("no header", None, Value::Null),
        (
            "not a bearer token",
            Some("Basic abc".to_owned()),
            Value::Null,
        ),
        (
            "garbage",
            Some("Bearer not-a-jwt".to_owned()),
            invalid.clone(),
        ),
        (
            "expired",
            Some(format!("Bearer {expired}")),
            invalid.clone(),
        ),
        (
            "not for the zumi api",
            Some(format!("Bearer {for_another_service}")),
            invalid,
        ),
        (
            "not a user's",
            Some(format!("Bearer {not_a_user}")),
            Value::Null,
        ),
    ];

    for (name, authorization, expected) in cases {
        let (status, body) = env.get_with("/api/threads", authorization.as_deref()).await;

        assert_eq!(status, StatusCode::UNAUTHORIZED, "{name}");
        assert_eq!(body, expected, "{name}");
    }

    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn answers_404_for_another_users_thread() {
    let env = Env::start().await;

    let (status, body) = env
        .get(&format!("/api/threads/{THEIR_THREAD}/messages"))
        .await;

    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["code"], "not_found");
    assert_eq!(env.harness.requests().len(), 1);
}

#[tokio::test]
async fn answers_404_to_a_thread_id_that_is_not_a_uuid() {
    let env = Env::start().await;

    for id in ["not-a-uuid", "%FF"] {
        let (status, body) = env.get(&format!("/api/threads/{id}/messages")).await;

        assert_eq!(status, StatusCode::NOT_FOUND, "{id}");
        assert_eq!(body["code"], "not_found", "{id}");
    }

    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn refuses_an_invalid_query() {
    let env = Env::start().await;

    let (ours, _) = env.get("/api/threads?kind=diary").await;

    let ours_before = env
        .get(&format!(
            "/api/threads/{MY_THREAD}/messages?before=yesterday"
        ))
        .await
        .0;

    assert!(env.harness.requests().is_empty());

    *env.harness.answer.lock().unwrap() = Some((StatusCode::UNPROCESSABLE_ENTITY, "{}"));
    let (theirs, body) = env.get("/api/threads?limit=0").await;

    assert_eq!(
        (ours, ours_before, theirs),
        (
            StatusCode::UNPROCESSABLE_ENTITY,
            StatusCode::UNPROCESSABLE_ENTITY,
            StatusCode::UNPROCESSABLE_ENTITY
        )
    );
    assert_eq!(body["code"], "invalid_request");
}

#[tokio::test]
async fn answers_502_with_a_plain_message_when_the_harness_fails() {
    let down = {
        let harness = FakeHarness::start(Vec::new(), Vec::new()).await;
        let closed = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", closed.local_addr().unwrap());
        drop(closed);
        Env::serve(harness, url).await
    };

    let broken = Env::start().await;

    *broken.harness.answer.lock().unwrap() = Some((
        StatusCode::INTERNAL_SERVER_ERROR,
        "Traceback (most recent call last)",
    ));

    let refused = Env::start().await;
    refused.keycloak.refusing.store(true, Ordering::SeqCst);
    let garbled = Env::start().await;
    *garbled.harness.answer.lock().unwrap() = Some((StatusCode::OK, "[{\"id\": 1}]"));

    for (name, env) in [
        ("down", down),
        ("500", broken),
        ("exchange refused", refused),
        ("garbled", garbled),
    ] {
        let (status, body) = env.get("/api/threads").await;

        assert_eq!(status, StatusCode::BAD_GATEWAY, "{name}");
        assert_eq!(
            body,
            json!({
                "code": "harness_unavailable",
                "message": "Chat history is unavailable right now. Try again.",
            }),
            "{name}"
        );
    }
}

#[tokio::test]
async fn asks_the_app_to_sign_in_again_when_keycloak_says_the_session_ended() {
    let env = Env::start().await;
    let token = env.keycloak.app_token(ME, |_| {});
    env.keycloak.sign_out(ME);

    let response = reqwest::Client::new()
        .get(format!("http://{}/api/threads", env.address))
        .bearer_auth(token)
        .send()
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    assert_eq!(
        response.headers()["www-authenticate"],
        r#"Bearer error="invalid_token""#
    );
    assert_eq!(
        response.json::<Value>().await.unwrap(),
        json!({
            "code": "unauthorized",
            "message": "Your session has ended. Sign in again.",
        })
    );
    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn health_answers_without_a_token() {
    let env = Env::start().await;

    let (status, body) = env.get_with("/health", None).await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        body,
        json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") })
    );
}

#[tokio::test]
async fn reads_and_saves_the_users_preferences_with_a_token_exchanged_for_the_harness() {
    let env = Env::start().await;

    let before = env.get("/api/preferences").await;

    let saved = env
        .put("/api/preferences", r#"{"approvals":"always_approve"}"#)
        .await;

    let after = env.get("/api/preferences").await;

    assert_eq!(before, (StatusCode::OK, json!({ "followUp": "queue" })));
    assert_eq!(
        saved,
        (StatusCode::OK, json!({ "approvals": "always_approve" }))
    );
    assert_eq!(
        after,
        (StatusCode::OK, json!({ "approvals": "always_approve" }))
    );
    assert_eq!(
        env.harness.preferences(ME),
        Some(json!({ "approvals": "always_approve" }))
    );

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 3);

    for request in requests {
        assert_eq!(request.path, "/preferences");
        assert_eq!(
            (&request.claims["aud"], &request.claims["sub"]),
            (&json!("zumi-harness"), &json!(ME.to_string())),
        );
    }
}

#[tokio::test]
async fn passes_the_users_switches_and_limits_through() {
    let env = Env::start().await;

    let chosen = json!({
        "capabilitiesOff": ["research", "google-calendar"],
        "runLimit": 0.25,
        "dailyLimit": 2.0,
    });

    let saved = env.put("/api/preferences", &chosen.to_string()).await;
    let after = env.get("/api/preferences").await;

    assert_eq!(saved, (StatusCode::OK, chosen.clone()));
    assert_eq!(after, (StatusCode::OK, chosen.clone()));
    assert_eq!(env.harness.preferences(ME), Some(chosen));
}

#[tokio::test]
async fn refuses_preferences_without_an_app_token() {
    let env = Env::start().await;

    let (read, _) = env.get_with("/api/preferences", None).await;

    let (saved, _) = env
        .send_with(
            Method::PUT,
            "/api/preferences",
            r#"{"followUp":"steer"}"#,
            None,
        )
        .await;

    assert_eq!(
        (read, saved),
        (StatusCode::UNAUTHORIZED, StatusCode::UNAUTHORIZED)
    );
    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn refuses_preferences_the_service_or_the_harness_cannot_accept() {
    let env = Env::start().await;

    let unknown = env.put("/api/preferences", r#"{"followUp":"now"}"#).await;
    let not_json = env.put("/api/preferences", "steer").await;

    assert!(env.harness.requests().is_empty());

    *env.harness.answer.lock().unwrap() = Some((StatusCode::UNPROCESSABLE_ENTITY, "{}"));
    let theirs = env.put("/api/preferences", r#"{"followUp":"steer"}"#).await;

    for (name, (status, body)) in [
        ("unknown", unknown),
        ("not json", not_json),
        ("theirs", theirs),
    ] {
        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{name}");
        assert_eq!(body["code"], "invalid_request", "{name}");
    }
}

#[tokio::test]
async fn answers_502_for_preferences_when_the_harness_fails() {
    let env = Env::start().await;
    *env.harness.answer.lock().unwrap() = Some((StatusCode::INTERNAL_SERVER_ERROR, "Traceback"));

    let (status, body) = env.get("/api/preferences").await;

    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert_eq!(
        body,
        json!({
            "code": "settings_not_loaded",
            "message": "Unable to load your settings right now. Try again.",
        })
    );

    let (status, body) = env.put("/api/preferences", r#"{"followUp":"steer"}"#).await;

    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert_eq!(
        body,
        json!({
            "code": "settings_not_applied",
            "message": "Unable to apply your settings right now. Try again.",
        })
    );
}
