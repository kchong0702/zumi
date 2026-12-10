mod fakes;

use std::{
    sync::{Arc, atomic::Ordering},
    time::Duration,
};

use fakes::{CLIENT_SECRET, FakeHarness, FakeKeycloak};
use reqwest::StatusCode;
use serde_json::{Value, json};
use uuid::Uuid;
use zumi_api::config::{App, Config, Database, Environment, Harness, LogFormat, Observability};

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
        "createdAt": "2026-12-10T01:00:01.25Z",
    })
}

struct Env {
    keycloak: Arc<FakeKeycloak>,
    harness: Arc<FakeHarness>,
    address: String,
}

impl Env {
    async fn start() -> Self {
        let harness = FakeHarness::start(
            vec![
                (ME, thread(MY_THREAD, "general", None)),
                (ME, thread(Uuid::from_u128(11), "subject", Some("ai"))),
                (SOMEONE_ELSE, thread(THEIR_THREAD, "general", None)),
            ],
            vec![message("user", "Hi"), message("assistant", "Hello")],
        )
        .await;
        let url = harness.url.clone();
        Self::serve(harness, url).await
    }

    async fn serve(harness: Arc<FakeHarness>, harness_url: String) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let config = Config {
            app: App {
                env: Environment::Dev,
                version: "test".into(),
                host: "127.0.0.1".into(),
                port: 0,
                request_timeout: Duration::from_secs(5),
            },
            observability: Observability {
                service_name: "zumi-api".into(),
                log_level: "info".into(),
                log_format: LogFormat::Text,
                tracing_enabled: false,
                otlp_endpoint: String::new(),
            },
            database: Database {
                url: String::new(),
                schema_name: "zumi_api".into(),
            },
            auth: keycloak_auth::Config {
                url: keycloak.url.parse().unwrap(),
                public_url: keycloak.url.parse().unwrap(),
                realm: "zumi".into(),
                client_id: "zumi-api".into(),
                client_secret: CLIENT_SECRET.into(),
            },
            harness: Harness {
                url: format!("{harness_url}/"),
                audience: "zumi-harness".into(),
                agents: vec!["zumi".into(), "sothoth".into()],
            },
        };
        let router = zumi_api::app(config).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        Self {
            keycloak,
            harness,
            address,
        }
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
}

#[tokio::test]
async fn lists_the_users_threads_with_a_token_exchanged_for_the_harness() {
    let env = Env::start().await;

    let (status, body) = env
        .get("/api/zumi/threads?kind=subject&subject=ai&limit=2&offset=1")
        .await;

    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(
        body,
        json!([
            thread(MY_THREAD, "general", None),
            thread(Uuid::from_u128(11), "subject", Some("ai")),
        ])
    );
    let requests = env.harness.requests();
    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].path, "/zumi/threads");
    assert_eq!(
        requests[0].query.as_deref(),
        Some("kind=subject&subject=ai&limit=2&offset=1")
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
async fn pages_a_threads_messages() {
    let env = Env::start().await;

    let (status, body) = env
        .get(&format!(
            "/api/zumi/threads/{MY_THREAD}/messages?before=2026-12-10T01:00:02.5Z&limit=2"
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
    assert_eq!(
        requests[0].path,
        format!("/zumi/threads/{MY_THREAD}/messages")
    );
    assert_eq!(
        requests[0].query.as_deref(),
        Some("before=2026-12-10T01%3A00%3A02.5Z&limit=2")
    );
}

#[tokio::test]
async fn sends_no_query_the_app_did_not() {
    let env = Env::start().await;

    env.get("/api/sothoth/threads").await;
    env.get(&format!("/api/sothoth/threads/{MY_THREAD}/messages"))
        .await;

    let queries: Vec<_> = env
        .harness
        .requests()
        .into_iter()
        .map(|request| (request.path, request.query))
        .collect();
    assert_eq!(
        queries,
        [
            ("/sothoth/threads".to_owned(), None),
            (format!("/sothoth/threads/{MY_THREAD}/messages"), None),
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
        let (status, body) = env
            .get_with("/api/zumi/threads", authorization.as_deref())
            .await;
        assert_eq!(status, StatusCode::UNAUTHORIZED, "{name}");
        assert_eq!(body, expected, "{name}");
    }
    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn answers_404_for_another_users_thread() {
    let env = Env::start().await;

    let (status, body) = env
        .get(&format!("/api/zumi/threads/{THEIR_THREAD}/messages"))
        .await;

    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body["code"], "not_found");
    assert_eq!(env.harness.requests().len(), 1);
}

#[tokio::test]
async fn answers_404_without_calling_the_harness() {
    let env = Env::start().await;
    let cases = [
        (
            "an agent not in the list",
            "/api/greeter/threads".to_owned(),
        ),
        (
            "an agent not in the list, messages",
            format!("/api/greeter/threads/{MY_THREAD}/messages"),
        ),
        (
            "a thread id that is not a UUID",
            "/api/zumi/threads/not-a-uuid/messages".to_owned(),
        ),
        ("an agent that is not UTF-8", "/api/%FF/threads".to_owned()),
    ];

    for (name, path) in cases {
        let (status, body) = env.get(&path).await;
        assert_eq!(status, StatusCode::NOT_FOUND, "{name}");
        assert_eq!(body["code"], "not_found", "{name}");
    }
    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn refuses_an_invalid_query() {
    let env = Env::start().await;

    let (ours, _) = env.get("/api/zumi/threads?kind=diary").await;
    let ours_before = env
        .get(&format!(
            "/api/zumi/threads/{MY_THREAD}/messages?before=yesterday"
        ))
        .await
        .0;
    assert!(env.harness.requests().is_empty());
    *env.harness.answer.lock().unwrap() = Some((StatusCode::UNPROCESSABLE_ENTITY, "{}"));
    let (theirs, body) = env.get("/api/zumi/threads?limit=0").await;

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
        let (status, body) = env.get("/api/zumi/threads").await;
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
        .get(format!("http://{}/api/zumi/threads", env.address))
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
    assert_eq!(body, json!({ "status": "ok", "version": "test" }));
}
