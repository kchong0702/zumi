use reqwest::{Method, StatusCode};
use serde_json::json;
use uuid::Uuid;

use crate::learner::Env;

const THREAD: Uuid = Uuid::from_u128(10);

#[tokio::test]
async fn lists_a_chats_approvals_without_anything_else_the_harness_adds() {
    let env = Env::start().await;

    env.harness_answers(
        StatusCode::OK,
        r#"[{ "id": "a1", "runId": "run-1", "threadId": "00000000-0000-0000-0000-00000000000a",
              "tool": "gmail_send_message", "args": { "to": "ali@example.com" }, "target": { "subject": "Lunch" },
              "reason": "It goes to Ali.",
              "question": { "provider": "Google", "title": "Allow Zumi to send this?",
              "message": "**To** ali@example.com",
              "choices": [{ "value": "ALLOW_ONCE", "label": "Allow once", "kind": "once" }] },
              "canAlwaysAllow": false, "status": "waiting", "toolCallId": "c1" }]"#,
    );

    let (status, approvals) = env
        .send(
            Method::GET,
            &format!("/api/approvals?threadId={THREAD}&before=2026-12-10T01:00:02.5Z&limit=50"),
            None,
        )
        .await;

    assert_eq!(status, StatusCode::OK, "{approvals}");
    assert_eq!(
        approvals,
        json!([{ "id": "a1", "runId": "run-1", "threadId": THREAD, "tool": "gmail_send_message",
            "args": { "to": "ali@example.com" }, "target": { "subject": "Lunch" },
              "reason": "It goes to Ali.",
            "question": { "provider": "Google", "title": "Allow Zumi to send this?",
                "message": "**To** ali@example.com",
                "choices": [{ "value": "ALLOW_ONCE", "label": "Allow once", "kind": "once" }] },
            "canAlwaysAllow": false, "status": "waiting" }])
    );

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].path, "/approvals");
    assert_eq!(
        requests[0].query.as_deref(),
        Some(format!("thread_id={THREAD}&before=2026-12-10T01%3A00%3A02.5Z&limit=50").as_str())
    );
}

#[tokio::test]
async fn lists_and_turns_off_what_the_user_always_allows() {
    let env = Env::start().await;
    env.harness_answers(StatusCode::OK, r#"["gmail_send_message"]"#);

    let (_, allowed) = env
        .send(Method::GET, "/api/approvals/always-allowed", None)
        .await;

    env.harness_answers(StatusCode::OK, "[]");

    let (status, left) = env
        .send(
            Method::DELETE,
            "/api/approvals/always-allowed/gmail_send_message",
            None,
        )
        .await;

    assert_eq!(allowed, json!(["gmail_send_message"]));
    assert_eq!((status, left), (StatusCode::OK, json!([])));
    assert_eq!(
        env.harness.requests()[1].path,
        "/approvals/always-allowed/gmail_send_message"
    );
}

#[tokio::test]
async fn asks_the_harness_nothing_for_a_name_no_tool_has() {
    let env = Env::start().await;

    let (status, _) = env
        .send(
            Method::DELETE,
            "/api/approvals/always-allowed/..%2F..%2Fpreferences",
            None,
        )
        .await;

    assert_eq!(status, StatusCode::NOT_FOUND);
    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn says_so_when_approvals_cannot_be_loaded() {
    let env = Env::start().await;
    env.harness_answers(StatusCode::INTERNAL_SERVER_ERROR, "{}");

    let (status, body) = env
        .send(
            Method::GET,
            &format!("/api/approvals?threadId={THREAD}"),
            None,
        )
        .await;

    assert_eq!(
        (status, &body["code"]),
        (StatusCode::BAD_GATEWAY, &json!("approvals_not_loaded"))
    );
}
