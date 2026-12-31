use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio_tungstenite::tungstenite::{self, http::StatusCode};
use uuid::Uuid;

use crate::common::{
    Env, Frame, WAIT,
    fakes::{FakeHarness, Script},
    user_message,
};

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

fn message_with(field: &str, value: Value) -> String {
    let mut message = user_message(Uuid::new_v4(), "Hi");
    message[field] = value;

    message.to_string()
}

fn refused_with(result: Result<crate::common::Client, tungstenite::Error>) -> StatusCode {
    match result {
        Err(tungstenite::Error::Http(response)) => response.status(),
        Err(error) => panic!("dial failed with {error}, want an HTTP refusal"),
        Ok(_) => panic!("dial succeeded, want an HTTP refusal"),
    }
}

#[sqlx::test(migrations = false)]
async fn refuses_a_socket_before_the_upgrade(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let user = Uuid::new_v4();
    let valid = format!("Bearer {}", env.keycloak.token(user, |_| {}));

    let id_token = format!(
        "Bearer {}",
        env.keycloak
            .token(user, |claims| claims["typ"] = json!("ID"))
    );

    let cases = [
        (
            "an invalid Authorization header",
            vec![("authorization", "Bearer nope")],
            StatusCode::UNAUTHORIZED,
        ),
        (
            "an ID token in the Authorization header",
            vec![("authorization", id_token.as_str())],
            StatusCode::UNAUTHORIZED,
        ),
        (
            "an origin outside the allow-list",
            vec![
                ("authorization", valid.as_str()),
                ("origin", "https://evil.example"),
            ],
            StatusCode::FORBIDDEN,
        ),
    ];

    for (name, headers, want) in cases {
        assert_eq!(refused_with(env.dial(&headers).await), want, "{name}");
    }
}

#[sqlx::test(migrations = false)]
async fn closes_a_socket_whose_auth_message_fails(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let user = Uuid::new_v4();

    let expired = env
        .keycloak
        .token(user, |claims| claims["exp"] = json!(now() - 3600));

    let other_audience = env
        .keycloak
        .token(user, |claims| claims["aud"] = json!("zumi-harness"));

    let cases = [
        ("no auth message", None),
        (
            "a first message that isn't auth",
            Some(user_message(Uuid::new_v4(), "hi")),
        ),
        (
            "an expired token",
            Some(json!({ "type": "auth", "token": expired })),
        ),
        (
            "another audience",
            Some(json!({ "type": "auth", "token": other_audience })),
        ),
    ];

    for (name, first) in cases {
        let mut client = env.dial(&[]).await.unwrap();

        if let Some(first) = first {
            client.send(first).await;
        }

        let frame = client.next().await;

        assert!(
            matches!(frame, Frame::Closed(Some(4401))),
            "{name}: got {frame:?}"
        );
    }
}

#[sqlx::test(migrations = false)]
async fn accepts_a_socket(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let user = Uuid::new_v4();
    let bearer = format!("Bearer {}", env.keycloak.token(user, |_| {}));
    let own_origin = format!("http://{}", env.address);

    let cases = [
        (
            "a header token and no Origin",
            vec![("authorization", bearer.as_str())],
            None,
        ),
        (
            "a token in the first message",
            vec![],
            Some(json!({ "type": "auth", "token": env.keycloak.token(user, |_| {}) })),
        ),
        (
            "an allowed Tauri origin",
            vec![
                ("authorization", bearer.as_str()),
                ("origin", "tauri://localhost"),
            ],
            None,
        ),
        (
            "the service's own origin",
            vec![
                ("authorization", bearer.as_str()),
                ("origin", own_origin.as_str()),
            ],
            None,
        ),
    ];

    for (name, headers, first) in cases {
        let mut client = env.dial(&headers).await.unwrap();

        if let Some(first) = first {
            client.send(first).await;
        }

        assert_eq!(client.expect_message().await["type"], "ready", "{name}");
    }
}

#[sqlx::test(migrations = false)]
async fn accepts_a_token_signed_with_a_rotated_key(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    env.connect(Uuid::new_v4()).await;

    env.keycloak.rotate();

    env.connect(Uuid::new_v4()).await;
}

#[sqlx::test(migrations = false)]
async fn a_refreshed_token_moves_the_expiry(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let user = Uuid::new_v4();
    let expires = now() + 2;

    let bearer = format!(
        "Bearer {}",
        env.keycloak
            .token(user, |claims| claims["exp"] = json!(expires))
    );

    let mut client = env.dial(&[("authorization", &bearer)]).await.unwrap();
    client.expect("ready").await;

    client
        .send(json!({ "type": "auth", "token": env.keycloak.token(user, |_| {}) }))
        .await;

    tokio::time::sleep(Duration::from_secs(expires - now() + 1)).await;
    client.send(json!({ "type": "cancel" })).await;

    assert_eq!(client.expect("error").await["code"], "bad_request");

    client
        .send(json!({ "type": "auth", "token": env.keycloak.token(Uuid::new_v4(), |_| {}) }))
        .await;

    client.expect_closed(4401).await;
}

#[sqlx::test(migrations = false)]
async fn closes_a_socket_when_its_token_expires(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let expires = now() + 2;

    let bearer = format!(
        "Bearer {}",
        env.keycloak
            .token(Uuid::new_v4(), |claims| claims["exp"] = json!(expires))
    );

    let mut client = env.dial(&[("authorization", &bearer)]).await.unwrap();
    client.expect("ready").await;

    client.expect_closed(4401).await;

    let closed_at = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();

    assert!(
        closed_at + Duration::from_millis(100) >= Duration::from_secs(expires),
        "closed at {closed_at:?}, before the token expired at {expires}"
    );
}

#[sqlx::test(migrations = false)]
async fn caps_the_sockets_waiting_to_authenticate(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(
        options,
        FakeHarness::start(Script::default()).await,
        |config| {
            config.websocket.max_unauthenticated = 1.try_into().unwrap();
            config.websocket.auth_timeout = Duration::from_secs(5);
        },
    )
    .await;

    let _waiting = env.dial(&[]).await.unwrap();

    assert_eq!(
        refused_with(env.dial(&[]).await),
        StatusCode::SERVICE_UNAVAILABLE
    );

    env.connect(Uuid::new_v4()).await;
}

fn decide_approval(decision: &Value) -> String {
    json!({
        "type": "decide_approval",
        "id": Uuid::new_v4(),
        "threadId": Uuid::new_v4(),
        "interruptId": "approval-1",
        "decision": decision,
    })
    .to_string()
}

fn decide_plan(decision: &Value, interrupt_id: &Value) -> String {
    json!({
        "type": "decide_plan",
        "id": Uuid::new_v4(),
        "threadId": Uuid::new_v4(),
        "interruptId": interrupt_id,
        "decision": decision,
    })
    .to_string()
}

fn zumi_file(value: &str) -> Value {
    json!({ "type": "file", "value": value, "provider": "zumi", "mimeType": "application/pdf" })
}

fn file_part(kind: &str, source: &Value) -> Value {
    json!({ "type": kind, "source": source, "metadata": { "filename": "slides.pdf" } })
}

#[sqlx::test(migrations = false)]
async fn answers_a_bad_message_with_bad_request(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;

    let cases = [
        ("not JSON", "hello".to_owned()),
        ("an unknown type", r#"{"type":"dance"}"#.to_owned()),
        (
            "a message whose id isn't a UUID",
            message_with("id", json!("1")),
        ),
        (
            "a message with no text",
            user_message(Uuid::new_v4(), "  ").to_string(),
        ),
        (
            "a message with no parts",
            message_with("content", json!([])),
        ),
        (
            "a message with the old text field",
            message_with("content", Value::Null),
        ),
        (
            "a message with an unknown part",
            message_with("content", json!([{ "type": "binary", "data": "aGk=" }])),
        ),
        (
            "a message with a picture from a URL",
            message_with(
                "content",
                json!([file_part(
                    "image",
                    &json!({ "type": "url", "value": "https://example.com/cat.png" })
                )]),
            ),
        ),
        (
            "a message with a file whose value isn't a SHA-256",
            message_with(
                "content",
                json!([file_part("document", &zumi_file("slides.pdf"))]),
            ),
        ),
        (
            "a message with audio",
            message_with(
                "content",
                json!([file_part("audio", &zumi_file(&"a".repeat(64)))]),
            ),
        ),
        (
            "a message with video",
            message_with(
                "content",
                json!([file_part("video", &zumi_file(&"a".repeat(64)))]),
            ),
        ),
        (
            "an edit with no parts",
            json!({ "type": "edit", "runId": Uuid::new_v4(), "content": [] }).to_string(),
        ),
        (
            "always allowing without the tool",
            decide_approval(&json!({ "type": "always_allow" })),
        ),
        (
            "always allowing a tool whose name isn't one",
            decide_approval(&json!({ "type": "always_allow", "tool": "gmail/send" })),
        ),
        (
            "a message without a threadId",
            message_with("threadId", Value::Null),
        ),
        (
            "a message whose threadId isn't a UUID",
            message_with("threadId", json!("1")),
        ),
        (
            "a message in an unknown mode",
            message_with("mode", json!("fast")),
        ),
        (
            "a plan decision without its interruptId",
            decide_plan(&json!({ "type": "start" }), &Value::Null),
        ),
        (
            "an unknown plan decision",
            decide_plan(&json!({ "type": "maybe" }), &json!("plan-1")),
        ),
        (
            "a plan edit that says no change",
            decide_plan(&json!({ "type": "edit", "change": " " }), &json!("plan-1")),
        ),
        (
            "an unknown answer to a waiting action",
            decide_approval(&json!({ "type": "maybe" })),
        ),
        (
            "an edited action without its args",
            decide_approval(&json!({ "type": "edit" })),
        ),
        (
            "always allowing without the tool",
            decide_approval(&json!({ "type": "always_allow" })),
        ),
        (
            "always allowing a tool whose name isn't one",
            decide_approval(&json!({ "type": "always_allow", "tool": "gmail/send" })),
        ),
        (
            "a resume without a runId",
            r#"{"type":"resume","lastEventId":3}"#.to_owned(),
        ),
        (
            "a resume with a negative lastEventId",
            format!(
                r#"{{"type":"resume","runId":"{}","lastEventId":-1}}"#,
                Uuid::new_v4()
            ),
        ),
        (
            "a cancel without a runId",
            r#"{"type":"cancel"}"#.to_owned(),
        ),
    ];

    for (name, raw) in cases {
        client.send_text(&raw).await;
        let error = client.expect("error").await;

        assert_eq!(error["code"], "bad_request", "{name}");
        assert!(!error["message"].as_str().unwrap().is_empty(), "{name}");
    }
}

#[sqlx::test(migrations = false)]
async fn closes_every_socket_when_the_service_stops(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;
    let mut waiting = env.dial(&[]).await.unwrap();

    env.relays.shutdown(WAIT).await;

    client.expect_closed(1001).await;
    waiting.expect_closed(1001).await;
}

#[sqlx::test(migrations = false)]
async fn closes_a_socket_that_sends_a_message_over_32_kib(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;
    let mut client = env.connect(Uuid::new_v4()).await;

    client
        .send(user_message(Uuid::new_v4(), &"x".repeat(32 << 10)))
        .await;

    let frame = client.next().await;

    assert!(matches!(frame, Frame::Closed(_)), "got {frame:?}");
}
