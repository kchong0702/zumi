use reqwest::{Method, StatusCode};
use serde_json::{Value, json};

use crate::learner::{Env, ME};

#[tokio::test]
async fn passes_the_users_usage_through() {
    let env = Env::start().await;

    let summary = r#"{
        "days": [
            { "day": "2026-12-25", "runs": 0, "cost": 0.0 },
            { "day": "2026-12-26", "runs": 2, "cost": 0.68 }
        ],
        "models": [
            { "agent": "zumi", "model": "gpt-6-luna", "tokens": 60000, "cost": 0.6 },
            { "agent": "zumi", "model": null, "tokens": 2, "cost": 0.0 }
        ],
        "tools": [
            { "tool": "web_search", "provider": "tavily", "calls": 10, "failures": 1, "cost": 0.08 },
            { "tool": "read_file", "provider": null, "calls": 3, "failures": 0, "cost": null }
        ],
        "topRuns": [
            {
                "runId": "run-1",
                "threadId": "00000000-0000-0000-0000-00000000000a",
                "kind": "general",
                "question": "What does a pod run?",
                "finishedAt": "2026-12-26T01:00:02.5Z",
                "tokens": 60000,
                "cost": 0.68
            },
            {
                "runId": "run-2",
                "threadId": "00000000-0000-0000-0000-00000000000b",
                "kind": "background",
                "question": null,
                "finishedAt": "2026-12-26T02:00:00Z",
                "tokens": 2,
                "cost": 0.0
            }
        ],
        "currency": "USD"
    }"#;

    env.harness_answers(StatusCode::OK, summary);

    let (status, body) = env.send(Method::GET, "/api/usage", None).await;

    let mut expected = serde_json::from_str::<Value>(summary).unwrap();
    expected["defaultDailyLimit"] = json!(5.0);

    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(body, expected);

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(
        (requests[0].path.as_str(), requests[0].query.as_deref()),
        ("/usage", None)
    );
    assert_eq!(
        (&requests[0].claims["aud"], &requests[0].claims["sub"]),
        (&json!("zumi-harness"), &json!(ME.to_string())),
    );
}

#[tokio::test]
async fn refuses_usage_without_an_app_token() {
    let env = Env::start().await;

    let response = reqwest::get(format!("http://{}/api/usage", env.address))
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    assert!(env.harness.requests().is_empty());
}

#[tokio::test]
async fn answers_502_for_usage_when_the_harness_fails() {
    let env = Env::start().await;
    env.harness_answers(StatusCode::INTERNAL_SERVER_ERROR, "Traceback");

    let answer = env.send(Method::GET, "/api/usage", None).await;

    assert_eq!(
        answer,
        (
            StatusCode::BAD_GATEWAY,
            json!({
                "code": "usage_not_loaded",
                "message": "Unable to load your usage right now. Try again.",
            })
        )
    );
}
