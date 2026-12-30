use std::{collections::BTreeMap, sync::atomic::Ordering, time::Duration};

use axum::http::StatusCode;
use opentelemetry::{global, trace::TracerProvider};
use opentelemetry_sdk::{propagation::TraceContextPropagator, trace::SdkTracerProvider};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::time::timeout;
use tracing_subscriber::layer::SubscriberExt;
use uuid::Uuid;

use crate::common::{
    Env, THREAD, WAIT,
    fakes::{
        CLIENT_SECRET, CLIENT_TOKEN, Chunk, FakeHarness, Script, event, event_without_id,
        harness_token, settings,
    },
    user_message,
};

fn events_path(run_id: Uuid) -> String {
    format!("/runs/{run_id}/events")
}

fn cancel_path(run_id: Uuid) -> String {
    format!("/runs/{run_id}/cancel")
}

async fn seed(env: &Env, run_id: Uuid, user: Uuid, status: &str, owner: Uuid) {
    sqlx::query(
        "INSERT INTO agent_runs (id, user_id, source, status, owner) VALUES ($1, $2, 'app', $3, $4)",
    )
    .bind(run_id)
    .bind(user)
    .bind(status)
    .bind(owner)
    .execute(&env.db)
    .await
    .unwrap();
}

fn kind_without_id(message: &Value) -> String {
    assert_eq!(message["type"], "event", "got {message}, want an event");
    assert!(
        message.get("eventId").is_none(),
        "got {message}, want no eventId"
    );

    message["event"]["type"].as_str().unwrap().to_owned()
}

fn with_settings(props: Value) -> Value {
    let mut props = props;

    props
        .as_object_mut()
        .unwrap()
        .extend(settings().as_object().unwrap().clone());

    props
}

fn run_error(message: &Value) -> (String, String) {
    assert_eq!(message["type"], "event", "got {message}, want an event");
    assert!(
        message.get("eventId").is_none(),
        "got {message}, want no eventId"
    );

    let event = &message["event"];

    assert_eq!(event["type"], "RUN_ERROR", "got {message}");

    (
        event["code"].as_str().unwrap().to_owned(),
        event["message"].as_str().unwrap().to_owned(),
    )
}

#[sqlx::test(migrations = false)]
async fn relays_a_run_and_records_its_end_before_sending_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        texts: vec!["Hello", " there"],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;

    sqlx::query(
        "CREATE FUNCTION slow() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN PERFORM pg_sleep(0.2); RETURN NEW; END $$",
    )
    .execute(&env.db)
    .await
    .unwrap();

    sqlx::query(
        "CREATE TRIGGER slow BEFORE UPDATE ON agent_runs FOR EACH ROW EXECUTE FUNCTION slow()",
    )
    .execute(&env.db)
    .await
    .unwrap();

    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    let app_token = env.keycloak.token(user, |_| {});

    let mut client = env
        .dial(&[("authorization", &format!("Bearer {app_token}"))])
        .await
        .unwrap();

    client.expect("ready").await;

    client.send(user_message(run_id, "Hi Zumi")).await;
    client.expect_events(run_id, 101..=104).await;

    let run = env.run(run_id).await;

    assert_eq!(
        (
            run.user_id,
            run.source.as_str(),
            run.status.as_str(),
            run.last_event_id
        ),
        (user, "app", "finished", 104),
    );
    assert!(run.owner.is_some());

    let posts = env.harness.requests("POST", "/runs");

    assert_eq!(posts.len(), 1);
    assert_eq!(
        posts[0].body,
        Some(json!({
            "threadId": THREAD,
            "runId": run_id,
            "messages": [{
                "id": run_id,
                "role": "user",
                "content": [{ "type": "text", "text": "Hi Zumi" }],
            }],
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": with_settings(json!({ "mode": "normal", "open_note": null, "timezone": null, "approval": null })),
        }))
    );
    assert_eq!(
        posts[0].authorization,
        format!("Bearer {}", harness_token(user))
    );

    let settings_reads = env
        .zumi_api
        .requests("GET", &format!("/api/users/{user}/settings"));

    assert_eq!(settings_reads.len(), 1);
    assert_eq!(
        settings_reads[0].authorization,
        format!("Bearer {CLIENT_TOKEN}")
    );

    let client_grant = BTreeMap::from(
        [
            ("grant_type", "client_credentials"),
            ("client_id", "zumi-channel"),
            ("client_secret", CLIENT_SECRET),
        ]
        .map(|(key, value)| (key.to_owned(), value.to_owned())),
    );

    assert_eq!(env.keycloak.client_grants(), vec![client_grant]);

    let exchange = BTreeMap::from(
        [
            (
                "grant_type",
                "urn:ietf:params:oauth:grant-type:token-exchange",
            ),
            ("subject_token", app_token.as_str()),
            (
                "subject_token_type",
                "urn:ietf:params:oauth:token-type:access_token",
            ),
            ("audience", "zumi-harness"),
            ("client_id", "zumi-channel"),
            ("client_secret", CLIENT_SECRET),
        ]
        .map(|(key, value)| (key.to_owned(), value.to_owned())),
    );

    assert_eq!(env.keycloak.exchanges(), vec![exchange]);
}

#[sqlx::test(migrations = false)]
async fn sends_each_message_to_its_thread_with_its_mode_open_note_and_timezone(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;

    for (mode, open_note, timezone, interrupt_id) in [
        ("normal", None, Some("Europe/Paris"), None),
        ("normal", None, None, Some("approval-1")),
        ("research", None, None, None),
        ("deep_research", None, None, None),
        ("normal", Some("Kubernetes/Pods.md"), None, None),
    ] {
        let (run_id, thread_id) = (Uuid::new_v4(), Uuid::new_v4());

        client
            .send(json!({
                "type": "message",
                "id": run_id,
                "threadId": thread_id,
                "mode": mode,
                "openNote": open_note,
                "timezone": timezone,
                "interruptId": interrupt_id,
                "content": [{ "type": "text", "text": "Hi" }],
            }))
            .await;

        client.expect_events(run_id, 101..=102).await;

        let posts = env.harness.requests("POST", "/runs");
        let body = posts.last().unwrap().body.as_ref().unwrap();

        assert_eq!(
            (&body["runId"], &body["threadId"], &body["forwardedProps"]),
            (
                &json!(run_id),
                &json!(thread_id),
                &with_settings(json!({
                    "mode": mode,
                    "open_note": open_note,
                    "timezone": timezone,
                    "approval": interrupt_id,
                }))
            ),
            "{mode} mode"
        );
    }
}

#[sqlx::test(migrations = false)]
async fn sends_its_trace_with_a_message_and_a_cancel(_: PgPoolOptions, options: PgConnectOptions) {
    global::set_text_map_propagator(TraceContextPropagator::new());
    let tracer = SdkTracerProvider::builder().build().tracer("test");

    tracing::subscriber::set_global_default(
        tracing_subscriber::registry().with(tracing_opentelemetry::layer().with_tracer(tracer)),
    )
    .unwrap();

    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;
    let run_id = Uuid::new_v4();

    client.send(user_message(run_id, "Hi")).await;
    client.expect_events(run_id, 101..=102).await;

    client
        .send(json!({ "type": "cancel", "runId": run_id }))
        .await;

    env.wait_for("the cancel", async || {
        !env.harness
            .requests("POST", &cancel_path(run_id))
            .is_empty()
    })
    .await;

    let message = env.harness.requests("POST", "/runs");
    let cancel = env.harness.requests("POST", &cancel_path(run_id));

    assert!(message[0].traceparent.is_some());
    assert!(cancel[0].traceparent.is_some());
}

#[sqlx::test(migrations = false)]
async fn sends_a_message_with_its_picture_and_file_as_content_parts(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;
    let run_id = Uuid::new_v4();

    let content = json!([
        { "type": "text", "text": "What's in this picture?" },
        {
            "type": "image",
            "source": {
                "type": "file",
                "value": "a".repeat(64),
                "provider": "zumi",
                "mimeType": "image/png",
            },
            "metadata": { "filename": "cat.png" },
        },
        {
            "type": "document",
            "source": {
                "type": "file",
                "value": "b".repeat(64),
                "provider": "zumi",
                "mimeType": "application/pdf",
            },
            "metadata": { "filename": "paper.pdf" },
        },
    ]);

    client
        .send(json!({
            "type": "message",
            "id": run_id,
            "threadId": THREAD,
            "content": content,
        }))
        .await;

    client.expect_events(run_id, 101..=102).await;

    let posts = env.harness.requests("POST", "/runs");

    assert_eq!(
        posts[0].body.as_ref().unwrap()["messages"],
        json!([{ "id": run_id, "role": "user", "content": content }])
    );
}

#[sqlx::test(migrations = false)]
async fn sends_its_trace_with_a_message_and_a_cancel(_: PgPoolOptions, options: PgConnectOptions) {
    global::set_text_map_propagator(TraceContextPropagator::new());
    let tracer = SdkTracerProvider::builder().build().tracer("test");

    tracing::subscriber::set_global_default(
        tracing_subscriber::registry().with(tracing_opentelemetry::layer().with_tracer(tracer)),
    )
    .unwrap();

    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;
    let run_id = Uuid::new_v4();

    client.send(user_message(run_id, "Hi")).await;
    client.expect_events(run_id, 101..=102).await;

    client
        .send(json!({ "type": "cancel", "runId": run_id }))
        .await;

    env.wait_for("the cancel", async || {
        !env.harness
            .requests("POST", &cancel_path(run_id))
            .is_empty()
    })
    .await;

    let message = env.harness.requests("POST", "/runs");
    let cancel = env.harness.requests("POST", &cancel_path(run_id));

    assert!(message[0].traceparent.is_some());
    assert!(cancel[0].traceparent.is_some());
}

#[sqlx::test(migrations = false)]
#[sqlx::test(migrations = false)]
async fn answers_a_waiting_action_with_the_users_decision_and_relays_what_follows(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let user = Uuid::new_v4();
    let mut client = env.connect(user).await;

    for (decision, payload) in [
        (json!({ "type": "allow" }), json!({ "type": "approve" })),
        (
            json!({ "type": "always_allow", "tool": "gmail_send_message" }),
            json!({ "type": "approve", "always": true }),
        ),
        (
            json!({ "type": "edit", "args": { "to": "ali@example.com" } }),
            json!({ "type": "edit", "args": { "to": "ali@example.com" } }),
        ),
        (json!({ "type": "deny" }), json!({ "type": "reject" })),
    ] {
        let run_id = Uuid::new_v4();

        client
            .send(json!({
                "type": "decide_approval",
                "id": run_id,
                "threadId": THREAD,
                "interruptId": "approval-1",
                "decision": decision,
            }))
            .await;

        client.expect_events(run_id, 101..=102).await;

        let posts = env.harness.requests("POST", "/runs");
        let body = posts.last().unwrap().body.as_ref().unwrap();

        assert_eq!(
            (&body["messages"], &body["resume"], &body["forwardedProps"]),
            (
                &json!([]),
                &json!([
                    { "interruptId": "approval-1", "status": "resolved", "payload": payload }
                ]),
                &settings(),
            )
        );
    }

    let always_allowed = format!("/api/users/{user}/always-allowed/gmail_send_message");

    env.wait_for("the tool to be always allowed", async || {
        !env.zumi_api.requests("PUT", &always_allowed).is_empty()
    })
    .await;

    let adds = env.zumi_api.requests("PUT", &always_allowed);

    assert_eq!(adds.len(), 1);
    assert_eq!(adds[0].authorization, format!("Bearer {CLIENT_TOKEN}"));
}

#[sqlx::test(migrations = false)]
async fn answers_always_allow_even_when_the_tool_cannot_be_added(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    *env.zumi_api.always_allow_status.lock().unwrap() = Some(StatusCode::SERVICE_UNAVAILABLE);

    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    let mut client = env.connect(user).await;

    client
        .send(json!({
            "type": "decide_approval",
            "id": run_id,
            "threadId": THREAD,
            "interruptId": "approval-1",
            "decision": { "type": "always_allow", "tool": "gmail_send_message" },
        }))
        .await;

    client.expect_events(run_id, 101..=102).await;

    let always_allowed = format!("/api/users/{user}/always-allowed/gmail_send_message");

    env.wait_for("the tool to be sent to the Zumi API", async || {
        !env.zumi_api.requests("PUT", &always_allowed).is_empty()
    })
    .await;

    env.wait_for("the run's end to be recorded", async || {
        env.run(run_id).await.status == "finished"
    })
    .await;

    assert!(
        client
            .next_within(Duration::from_millis(200))
            .await
            .is_none()
    );
}

#[sqlx::test(migrations = false)]
async fn always_allows_nothing_when_the_harness_refuses_the_answer(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        post_status: Some(StatusCode::CONFLICT),
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    let mut client = env.connect(user).await;

    client
        .send(json!({
            "type": "decide_approval",
            "id": run_id,
            "threadId": THREAD,
            "interruptId": "approval-1",
            "decision": { "type": "always_allow", "tool": "gmail_send_message" },
        }))
        .await;

    let error = client.expect("error").await;

    assert_eq!(
        (&error["code"], &error["runId"]),
        (&json!("run_in_progress"), &json!(run_id))
    );
    assert!(
        env.zumi_api
            .requests(
                "PUT",
                &format!("/api/users/{user}/always-allowed/gmail_send_message")
            )
            .is_empty()
    );
}

#[sqlx::test(migrations = false)]
async fn starts_no_run_when_the_zumi_api_refuses_the_users_settings(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;
    *env.zumi_api.settings_status.lock().unwrap() = Some(StatusCode::NOT_FOUND);
    let run_id = Uuid::new_v4();

    client.send(user_message(run_id, "Hi")).await;

    let error = client.expect("error").await;

    assert_eq!(
        (&error["code"], &error["runId"]),
        (&json!("harness_error"), &json!(run_id))
    );
    assert!(env.harness.requests("POST", "/runs").is_empty());

    let recorded: i64 = sqlx::query_scalar("SELECT count(*) FROM agent_runs")
        .fetch_one(&env.db)
        .await
        .unwrap();

    assert_eq!(recorded, 0);
}

#[sqlx::test(migrations = false)]
async fn tries_again_when_the_users_settings_cannot_be_read_for_now(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;

    let failures: [fn(&Env); 2] = [
        |env: &Env| {
            env.keycloak
                .refuses_client_grants
                .store(true, Ordering::SeqCst);
        },
        |env: &Env| {
            *env.zumi_api.settings_status.lock().unwrap() = Some(StatusCode::SERVICE_UNAVAILABLE);
        },
    ];

    for fail in failures {
        fail(&env);
        let run_id = Uuid::new_v4();

        client.send(user_message(run_id, "Hi")).await;

        assert_eq!(client.expect("status").await["state"], "reconnecting");

        *env.zumi_api.settings_status.lock().unwrap() = None;
        env.keycloak
            .refuses_client_grants
            .store(false, Ordering::SeqCst);

        let mut message = client.expect("status").await;

        while message["state"] == "reconnecting" {
            message = client.expect("status").await;
        }

        assert_eq!(message["state"], "reconnected");
        client.expect_events(run_id, 101..=102).await;
    }
}

#[sqlx::test(migrations = false)]
async fn shows_the_harness_reason_for_a_run_it_refused_to_start(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    for (status, detail, code, message) in [
        (
            StatusCode::PAYMENT_REQUIRED,
            json!("You've reached your daily limit of $5.00."),
            "daily_limit_reached",
            "You've reached your daily limit of $5.00.",
        ),
        (
            StatusCode::CONFLICT,
            json!({ "code": "research_off", "message": "Research is switched off." }),
            "research_off",
            "Research is switched off.",
        ),
    ] {
        let harness = FakeHarness::start(Script {
            post_status: Some(status),
            post_detail: Some(detail),
            ..Script::default()
        })
        .await;

        let env = Env::start(options.clone(), harness, |_| {}).await;
        let run_id = Uuid::new_v4();
        let mut client = env.connect(Uuid::new_v4()).await;

        client.send(user_message(run_id, "Hi")).await;

        let error = client.expect("error").await;

        assert_eq!(
            (&error["code"], &error["runId"], &error["message"]),
            (&json!(code), &json!(run_id), &json!(message))
        );
    }
}

#[sqlx::test(migrations = false)]
async fn resumes_a_waiting_plan_with_the_users_decision_and_relays_what_follows(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let user = Uuid::new_v4();
    let mut client = env.connect(user).await;
    let mut phone = env.connect(user).await;

    for (decision, payload) in [
        (json!({ "type": "start" }), json!({ "type": "approve" })),
        (
            json!({ "type": "edit", "change": "Also cover backups" }),
            json!({ "type": "respond", "message": "Also cover backups" }),
        ),
        (json!({ "type": "discard" }), json!({ "type": "reject" })),
    ] {
        let run_id = Uuid::new_v4();

        client
            .send(json!({
                "type": "decide_plan",
                "id": run_id,
                "threadId": THREAD,
                "interruptId": "plan-1",
                "decision": decision,
            }))
            .await;

        client.expect_events(run_id, 101..=102).await;
        phone.expect_events(run_id, 101..=102).await;

        let posts = env.harness.requests("POST", "/runs");

        assert_eq!(
            posts.last().unwrap().body,
            Some(json!({
                "threadId": THREAD,
                "runId": run_id,
                "messages": [],
                "resume": [
                    { "interruptId": "plan-1", "status": "resolved", "payload": payload }
                ],
                "state": {},
                "tools": [],
                "context": [],
                "forwardedProps": settings(),
            }))
        );

        let run = env.run(run_id).await;

        assert_eq!((run.user_id, run.status.as_str()), (user, "finished"));
    }
}

#[sqlx::test(migrations = false)]
async fn refuses_a_message_to_another_users_thread(_: PgPoolOptions, options: PgConnectOptions) {
    let others_thread = Uuid::new_v4();

    let harness = FakeHarness::start(Script {
        others_thread: Some(others_thread),
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;

    let run_id = Uuid::new_v4();
    let mut message = user_message(run_id, "Hi");
    message["threadId"] = json!(others_thread);
    client.send(message).await;

    let error = client.expect("error").await;

    assert_eq!(
        (&error["code"], &error["runId"]),
        (&json!("not_found"), &json!(run_id))
    );

    let recorded: i64 = sqlx::query_scalar("SELECT count(*) FROM agent_runs")
        .fetch_one(&env.db)
        .await
        .unwrap();

    assert_eq!(recorded, 0);
}

#[sqlx::test(migrations = false)]
async fn fans_events_out_to_every_socket_of_the_user(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        texts: vec!["Hello"],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    let mut laptop = env.connect(user).await;
    let mut phone = env.connect(user).await;
    let mut stranger = env.connect(Uuid::new_v4()).await;

    laptop.send(user_message(run_id, "Hi")).await;
    laptop.expect_events(run_id, 101..=103).await;
    phone.expect_events(run_id, 101..=103).await;

    stranger.send(json!({ "type": "cancel" })).await;

    assert_eq!(stranger.expect("error").await["code"], "bad_request");
}

#[sqlx::test(migrations = false)]
async fn stops_when_the_app_leaves_and_resumes_after_its_last_event(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one", "two", "three"],
        post_sends: Some(2),
        post_then: vec![Chunk::Hold],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    let mut first = env.connect(user).await;
    first.send(user_message(run_id, "Count to three")).await;
    first.expect_events(run_id, 101..=102).await;

    drop(first);

    timeout(WAIT, env.harness.left.notified())
        .await
        .expect("the relay closed the harness stream after the app left");

    env.wait_for("event 102 to be recorded", async || {
        env.run(run_id).await.last_event_id == 102
    })
    .await;

    assert_eq!(env.run(run_id).await.status, "running");

    let mut second = env.connect(user).await;

    second
        .send(json!({ "type": "resume", "runId": run_id, "lastEventId": 102 }))
        .await;

    second.expect_events(run_id, 103..=105).await;
    let gets = env.harness.requests("GET", &events_path(run_id));

    assert_eq!(gets.len(), 1);
    assert_eq!(gets[0].last_event_id.as_deref(), Some("102"));
    assert_eq!(
        gets[0].authorization,
        format!("Bearer {}", harness_token(user))
    );

    env.wait_for("the run's end to be recorded", async || {
        env.run(run_id).await.status == "finished"
    })
    .await;
}

#[sqlx::test(migrations = false)]
async fn cancels_only_the_users_own_runs(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let (user, run_id, others_run) = (Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());
    seed(&env, run_id, user, "running", Uuid::new_v4()).await;
    seed(&env, others_run, Uuid::new_v4(), "running", Uuid::new_v4()).await;
    let mut client = env.connect(user).await;

    for unknown in [Uuid::new_v4(), others_run] {
        client
            .send(json!({ "type": "cancel", "runId": unknown }))
            .await;

        let error = client.expect("error").await;

        assert_eq!(
            (&error["code"], &error["runId"]),
            (&json!("not_found"), &json!(unknown))
        );
    }

    client
        .send(json!({ "type": "cancel", "runId": run_id }))
        .await;

    env.wait_for("the harness to get the cancel", async || {
        env.harness.requests("POST", &cancel_path(run_id)).len() == 1
    })
    .await;

    assert_eq!(
        env.harness.requests("POST", &cancel_path(run_id))[0].authorization,
        format!("Bearer {}", harness_token(user))
    );
    assert!(
        env.harness
            .requests("POST", &cancel_path(others_run))
            .is_empty()
    );
}

#[sqlx::test(migrations = false)]
async fn edits_deletes_and_sends_now_a_queued_run(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    seed(&env, run_id, user, "running", Uuid::new_v4()).await;
    let mut client = env.connect(user).await;
    let run = format!("/runs/{run_id}");

    for (message, method, path) in [
        (
            json!({
                "type": "edit",
                "runId": run_id,
                "content": [{ "type": "text", "text": "Say bye" }],
            }),
            "PUT",
            format!("{run}/message"),
        ),
        (
            json!({ "type": "send_now", "runId": run_id }),
            "POST",
            format!("{run}/send-now"),
        ),
        (
            json!({ "type": "delete", "runId": run_id }),
            "DELETE",
            run.clone(),
        ),
    ] {
        client.send(message).await;

        env.wait_for("the harness to get the run action", async || {
            env.harness.requests(method, &path).len() == 1
        })
        .await;

        assert_eq!(
            env.harness.requests(method, &path)[0].authorization,
            format!("Bearer {}", harness_token(user))
        );
    }

    assert_eq!(
        env.harness.requests("PUT", &format!("{run}/message"))[0].body,
        Some(json!({
            "id": run_id,
            "role": "user",
            "content": [{ "type": "text", "text": "Say bye" }],
        }))
    );
}

#[sqlx::test(migrations = false)]
async fn answers_not_queued_once_a_run_left_the_queue_but_not_to_a_cancel(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let script = Script {
        action_status: Some(StatusCode::CONFLICT),
        ..Script::default()
    };

    let env = Env::start(options, FakeHarness::start(script).await, |_| {}).await;
    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    seed(&env, run_id, user, "running", Uuid::new_v4()).await;
    let mut client = env.connect(user).await;

    client
        .send(json!({ "type": "delete", "runId": run_id }))
        .await;

    let error = client.expect("error").await;

    assert_eq!(
        (&error["code"], &error["runId"]),
        (&json!("not_queued"), &json!(run_id))
    );

    client
        .send(json!({ "type": "cancel", "runId": run_id }))
        .await;

    let error = client.expect("error").await;

    assert_eq!(
        (&error["code"], &error["runId"]),
        (&json!("run_in_progress"), &json!(run_id))
    );
}

#[sqlx::test(migrations = false)]
async fn records_a_cancelled_outcome(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        texts: vec!["Hel"],
        cancelled: true,
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Hi")).await;
    client.expect_events(run_id, 101..=103).await;

    let run = env.run(run_id).await;

    assert_eq!((run.status.as_str(), run.last_event_id), ("cancelled", 103));
}

#[sqlx::test(migrations = false)]
async fn reconnects_with_backoff_and_carries_on_after_the_last_event(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one", "two"],
        post_sends: Some(2),
        events_failures: 2,
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Count to two")).await;
    client.expect_events(run_id, 101..=102).await;

    for attempt in 1..=3 {
        let status = client.expect("status").await;

        assert_eq!(
            (&status["runId"], &status["state"], &status["attempt"]),
            (&json!(run_id), &json!("reconnecting"), &json!(attempt))
        );
        assert!(
            status["retryAt"].is_string(),
            "got {status}, want a retryAt"
        );
    }

    assert_eq!(client.expect("status").await["state"], "reconnected");

    client.expect_events(run_id, 103..=104).await;

    for get in env.harness.requests("GET", &events_path(run_id)) {
        assert_eq!(get.last_event_id.as_deref(), Some("102"));
    }
}

#[sqlx::test(migrations = false)]
async fn relays_the_start_queued_notice_and_end_the_harness_sends_without_an_id(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        post_sends: Some(0),
        post_then: vec![
            event_without_id(r#"{"type":"RUN_STARTED"}"#),
            event_without_id(r#"{"type":"CUSTOM","name":"run_queued"}"#),
            event(1, r#"{"type":"TEXT_MESSAGE_CONTENT","delta":"one"}"#),
            event(2, r#"{"type":"TEXT_MESSAGE_CONTENT","delta":"two"}"#),
            event(3, r#"{"type":"TEXT_MESSAGE_CONTENT","delta":"three"}"#),
            event_without_id(r#"{"type":"RUN_FINISHED"}"#),
        ],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Count to three")).await;

    assert_eq!(
        kind_without_id(&client.expect_message().await),
        "RUN_STARTED"
    );
    assert_eq!(kind_without_id(&client.expect_message().await), "CUSTOM");
    client.expect_events(run_id, 1..=3).await;
    assert_eq!(
        kind_without_id(&client.expect_message().await),
        "RUN_FINISHED"
    );
    assert!(
        client
            .next_within(Duration::from_millis(300))
            .await
            .is_none(),
        "got a message after the run's end"
    );

    let run = env.run(run_id).await;

    assert_eq!((run.status.as_str(), run.last_event_id), ("finished", 3));
    assert!(env.harness.requests("GET", &events_path(run_id)).is_empty());
}

#[sqlx::test(migrations = false)]
async fn finishes_a_run_whose_end_comes_without_an_id_after_a_reconnect(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        post_sends: Some(0),
        post_then: vec![
            event_without_id(r#"{"type":"RUN_STARTED"}"#),
            event(1, r#"{"type":"TEXT_MESSAGE_CONTENT","delta":"one"}"#),
            event(2, r#"{"type":"TEXT_MESSAGE_CONTENT","delta":"two"}"#),
            event(3, r#"{"type":"TEXT_MESSAGE_CONTENT","delta":"three"}"#),
        ],
        events_answer: Some(vec![event_without_id(r#"{"type":"RUN_FINISHED"}"#)]),
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Count to three")).await;

    assert_eq!(
        kind_without_id(&client.expect_message().await),
        "RUN_STARTED"
    );
    client.expect_events(run_id, 1..=3).await;
    assert_eq!(client.expect("status").await["state"], "reconnecting");
    assert_eq!(client.expect("status").await["state"], "reconnected");
    assert_eq!(
        kind_without_id(&client.expect_message().await),
        "RUN_FINISHED"
    );

    let run = env.run(run_id).await;
    let gets = env.harness.requests("GET", &events_path(run_id));

    assert_eq!((run.status.as_str(), run.last_event_id), ("finished", 3));
    assert_eq!(gets.len(), 1);
    assert_eq!(gets[0].last_event_id.as_deref(), Some("3"));
}

#[sqlx::test(migrations = false)]
async fn gives_up_when_the_harness_stays_away(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one"],
        post_sends: Some(1),
        events_failures: usize::MAX,
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |config| {
        config.relay.give_up_after = Duration::from_millis(150);
    })
    .await;

    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Hi")).await;
    client.expect_events(run_id, 101..=101).await;
    let mut message = client.expect("status").await;
    while message["type"] == "status" {
        assert_eq!(message["state"], "reconnecting");

        message = client.expect_message().await;
    }

    assert_eq!(
        run_error(&message),
        (
            "timeout".to_owned(),
            "The assistant stopped responding. Send your message again.".to_owned()
        )
    );

    env.wait_for("the harness to get a cancel", async || {
        env.harness.requests("POST", &cancel_path(run_id)).len() == 1
    })
    .await;

    let run = env.run(run_id).await;

    assert_eq!((run.status.as_str(), run.last_event_id), ("error", 101));
}

#[sqlx::test(migrations = false)]
async fn gives_up_when_reconnects_bring_nothing_new(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one", "two"],
        post_sends: Some(2),
        events_replay: true,
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |config| {
        config.relay.give_up_after = Duration::from_millis(150);
    })
    .await;

    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Count to two")).await;
    client.expect_events(run_id, 101..=102).await;
    let mut attempts = 0;
    let mut message = client.expect("status").await;
    while message["type"] == "status" {
        if message["state"] == "reconnecting" {
            assert_eq!(
                message["attempt"],
                attempts + 1,
                "a stream with nothing new reset the backoff"
            );

            attempts += 1;
        }

        message = client.expect_message().await;
    }

    assert_eq!(run_error(&message).0, "timeout");
    assert!(
        attempts >= 2,
        "reconnected {attempts} times, want at least 2"
    );
    assert!(env.harness.requests("GET", &events_path(run_id)).len() >= 2);

    let run = env.run(run_id).await;

    assert_eq!((run.status.as_str(), run.last_event_id), ("error", 102));
}

#[sqlx::test(migrations = false)]
async fn passes_on_the_harness_refusal(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        post_status: Some(StatusCode::CONFLICT),
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Hi")).await;

    let error = client.expect("error").await;

    assert_eq!(
        (&error["code"], &error["runId"], &error["message"]),
        (
            &json!("run_in_progress"),
            &json!(run_id),
            &json!("Another run is running on this thread")
        )
    );

    let recorded: i64 = sqlx::query_scalar("SELECT count(*) FROM agent_runs")
        .fetch_one(&env.db)
        .await
        .unwrap();

    assert_eq!(recorded, 0);
}

#[sqlx::test(migrations = false)]
async fn relays_a_run_it_could_not_record(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        texts: vec!["Hello"],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;

    sqlx::query(
        "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'the database is down'; END $$",
    )
    .execute(&env.db)
    .await
    .unwrap();

    sqlx::query(
        "CREATE TRIGGER refuse BEFORE INSERT ON agent_runs FOR EACH ROW EXECUTE FUNCTION refuse()",
    )
    .execute(&env.db)
    .await
    .unwrap();

    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Hi")).await;

    client.expect_events(run_id, 101..=103).await;

    let recorded: i64 = sqlx::query_scalar("SELECT count(*) FROM agent_runs")
        .fetch_one(&env.db)
        .await
        .unwrap();

    assert_eq!(recorded, 0);
}

#[sqlx::test(migrations = false)]
async fn handles_a_reused_message_id(_: PgPoolOptions, options: PgConnectOptions) {
    let user = Uuid::new_v4();

    let cases = [
        (
            "another user's run",
            Uuid::new_v4(),
            "running",
            Some("not_found"),
        ),
        (
            "the user's finished run",
            user,
            "finished",
            Some("run_ended"),
        ),
        (
            "the user's cancelled run",
            user,
            "cancelled",
            Some("run_ended"),
        ),
        ("the user's running run", user, "running", None),
    ];

    let harness = FakeHarness::start(Script {
        texts: vec!["Hello"],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let mut client = env.connect(user).await;
    for (name, owner, status, want) in cases {
        let (run_id, seeded_owner) = (Uuid::new_v4(), Uuid::new_v4());
        seed(&env, run_id, owner, status, seeded_owner).await;

        let message = user_message(run_id, "Hi again");
        client.send(message).await;

        if let Some(code) = want {
            let error = client.expect("error").await;

            assert_eq!(
                (&error["code"], &error["runId"]),
                (&json!(code), &json!(run_id)),
                "{name}"
            );
        } else {
            client.expect_events(run_id, 101..=103).await;
            let gets = env.harness.requests("GET", &events_path(run_id));

            assert_eq!(gets.len(), 1, "{name}");
            assert_eq!(gets[0].last_event_id.as_deref(), Some("0"), "{name}");
            assert_ne!(
                env.run(run_id).await.owner,
                Some(seeded_owner),
                "{name}: the relay did not lease the run"
            );
        }
    }

    assert!(env.harness.requests("POST", "/runs").is_empty());
}

#[sqlx::test(migrations = false)]
async fn relays_a_message_id_once_while_its_run_is_relayed(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one"],
        post_sends: Some(1),
        post_then: vec![Chunk::Hold],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;
    client.send(user_message(run_id, "Hi")).await;
    client.expect_events(run_id, 101..=101).await;

    client.send(user_message(run_id, "Hi")).await;

    assert!(
        client
            .next_within(Duration::from_millis(300))
            .await
            .is_none()
    );
    assert_eq!(env.harness.requests("POST", "/runs").len(), 1);
    assert!(env.harness.requests("GET", &events_path(run_id)).is_empty());
}

#[sqlx::test(migrations = false)]
async fn ends_the_run_on_a_malformed_event(_: PgPoolOptions, options: PgConnectOptions) {
    let cases = [
        (
            "an id that isn't a number",
            Chunk::Data("id: abc\ndata: {\"type\":\"TEXT_MESSAGE_CONTENT\"}\n\n".into()),
            101,
        ),
        ("data that isn't JSON", event(102, "hello"), 101),
        (
            "an event over max_event_bytes",
            event(102, &format!("\"{}\"", "x".repeat(4096))),
            101,
        ),
    ];

    for (name, raw, relayed) in cases {
        let harness = FakeHarness::start(Script {
            texts: vec!["one"],
            post_sends: Some(usize::from(relayed > 0)),
            post_then: vec![raw],
            ..Script::default()
        })
        .await;

        let env = Env::start(options.clone(), harness, |config| {
            config.harness.max_event_bytes = 1024.try_into().unwrap();
        })
        .await;

        let run_id = Uuid::new_v4();
        let mut client = env.connect(Uuid::new_v4()).await;

        client.send(user_message(run_id, "Hi")).await;

        if relayed > 0 {
            client.expect_events(run_id, 101..=relayed).await;
        }

        assert_eq!(
            run_error(&client.expect_message().await),
            (
                "malformed_event".to_owned(),
                "The assistant sent a reply that could not be read. Send your message again."
                    .to_owned()
            ),
            "{name}"
        );

        env.wait_for("the harness to get a cancel", async || {
            env.harness.requests("POST", &cancel_path(run_id)).len() == 1
        })
        .await;

        let run = env.run(run_id).await;

        assert_eq!(
            (run.status.as_str(), run.last_event_id),
            ("error", relayed),
            "{name}"
        );
    }
}

#[sqlx::test(migrations = false)]
async fn closes_a_socket_too_slow_to_keep_up(_: PgPoolOptions, options: PgConnectOptions) {
    let texts = vec![&*Box::leak("x".repeat(256 << 10).into_boxed_str()); 64];

    let harness = FakeHarness::start(Script {
        texts,
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |config| {
        config.websocket.send_buffer = 2.try_into().unwrap();
    })
    .await;

    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Talk a lot")).await;

    env.wait_for("the run's end to be recorded", async || {
        sqlx::query_scalar::<_, String>("SELECT status FROM agent_runs WHERE id = $1")
            .bind(run_id)
            .fetch_optional(&env.db)
            .await
            .unwrap()
            .as_deref()
            == Some("finished")
    })
    .await;

    client.expect_closed(1008).await;
}

#[sqlx::test(migrations = false)]
async fn stops_relaying_a_run_another_process_took_over(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one"],
        post_sends: Some(2),
        post_then: vec![
            Chunk::Pause(Duration::from_millis(200)),
            event(103, r#"{"type":"RUN_FINISHED"}"#),
        ],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |config| {
        config.relay.persist_interval = Duration::ZERO;
    })
    .await;

    let (run_id, other_owner) = (Uuid::new_v4(), Uuid::new_v4());
    let mut client = env.connect(Uuid::new_v4()).await;
    client.send(user_message(run_id, "Say one thing")).await;
    client.expect_events(run_id, 101..=102).await;

    let mut takeover = env.db.begin().await.unwrap();

    sqlx::query("UPDATE agent_runs SET owner = $2 WHERE id = $1")
        .bind(run_id)
        .bind(other_owner)
        .execute(&mut *takeover)
        .await
        .unwrap();

    tokio::time::sleep(Duration::from_millis(400)).await;
    takeover.commit().await.unwrap();

    let frame = client.next_within(Duration::from_millis(500)).await;

    assert!(
        frame.is_none(),
        "got {frame:?} after another process took the run over"
    );

    let run = env.run(run_id).await;

    assert_eq!(
        (run.owner, run.status.as_str(), run.last_event_id),
        (Some(other_owner), "running", 102)
    );
}

#[sqlx::test(migrations = false)]
async fn shutdown_stops_every_relay_and_waits_for_it(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one", "two"],
        post_sends: Some(2),
        post_then: vec![Chunk::Hold],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;
    client.send(user_message(run_id, "Count")).await;
    client.expect_events(run_id, 101..=102).await;

    env.relays.shutdown(WAIT).await;

    let run = env.run(run_id).await;

    assert_eq!((run.status.as_str(), run.last_event_id), ("running", 102));

    timeout(WAIT, env.harness.left.notified())
        .await
        .expect("the relay closed the harness stream");
}

#[sqlx::test(migrations = false)]
async fn shutdown_cancels_a_relay_that_outlasts_the_timeout(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one"],
        post_sends: Some(2),
        post_then: vec![Chunk::Hold],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |_| {}).await;
    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;
    client.send(user_message(run_id, "Say one thing")).await;
    client.expect_events(run_id, 101..=102).await;
    let mut locked = env.db.begin().await.unwrap();

    sqlx::query("SELECT id FROM agent_runs WHERE id = $1 FOR UPDATE")
        .bind(run_id)
        .execute(&mut *locked)
        .await
        .unwrap();

    timeout(WAIT, env.relays.shutdown(Duration::from_millis(100)))
        .await
        .expect("the relay was cancelled");
}

#[sqlx::test(migrations = false)]
async fn reads_the_harness_stream_as_server_sent_events(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let pause = Chunk::Pause(Duration::from_millis(60));
    let ping = Chunk::Data(": ping\n\n".into());

    let harness = FakeHarness::start(Script {
        texts: vec!["slow"],
        post_sends: Some(0),
        post_then: vec![
            event(101, r#"{"type":"RUN_STARTED"}"#),
            pause.clone(),
            ping.clone(),
            pause.clone(),
            ping,
            pause,
            Chunk::Data("id: 102\r\ndata: {\"type\":\r\ndata: \"RUN_FINISHED\"}\r\n\r\n".into()),
        ],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |config| {
        config.harness.idle_timeout = Duration::from_millis(100);
    })
    .await;

    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Take your time")).await;

    client.expect_events(run_id, 101..=102).await;

    assert_eq!(env.run(run_id).await.status, "finished");
}

#[sqlx::test(migrations = false)]
async fn reconnects_when_the_stream_stays_silent(_: PgPoolOptions, options: PgConnectOptions) {
    let harness = FakeHarness::start(Script {
        texts: vec!["one"],
        post_sends: Some(1),
        post_then: vec![Chunk::Hold],
        ..Script::default()
    })
    .await;

    let env = Env::start(options, harness, |config| {
        config.harness.idle_timeout = Duration::from_millis(100);
    })
    .await;

    let run_id = Uuid::new_v4();
    let mut client = env.connect(Uuid::new_v4()).await;

    client.send(user_message(run_id, "Hi")).await;
    client.expect_events(run_id, 101..=101).await;

    assert_eq!(client.expect("status").await["state"], "reconnecting");

    client.expect("status").await;
    client.expect_events(run_id, 102..=103).await;
}
