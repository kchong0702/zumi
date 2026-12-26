use reqwest::{Method, StatusCode};
use serde_json::json;
use uuid::Uuid;

use crate::learner::Env;

const ME: Uuid = Uuid::from_u128(1);
const THREAD: Uuid = Uuid::from_u128(10);
const NOTE: &str = "/api/experiments/modulo-hits/note";

#[tokio::test]
async fn lists_a_chats_experiments_without_anything_else_the_harness_adds() {
    let env = Env::start().await;

    env.harness_answers(
        StatusCode::OK,
        r#"[{ "runId": "run-1", "name": "modulo-hits", "claim": "Nine in ten.",
              "prediction": { "metric": "accuracy", "operator": ">=", "threshold": "0.8" },
              "run": "run_12", "verdict": "refuted", "result": { "accuracy": "0.75" },
              "durationMs": 1200, "codePath": "experiments/modulo-hits",
              "error": "Traceback" },
            { "runId": "run-1", "name": "still-going", "claim": "It ends.",
              "prediction": { "metric": "s", "operator": "<", "threshold": "1" },
              "run": null, "verdict": null, "result": {}, "durationMs": null, "codePath": null }]"#,
    );

    let (status, experiments) = env
        .send(
            Method::GET,
            &format!("/api/experiments?threadId={THREAD}&before=2026-12-10T01:00:02.5Z&limit=50"),
            None,
        )
        .await;

    assert_eq!(status, StatusCode::OK, "{experiments}");
    assert_eq!(
        experiments,
        json!([
            { "runId": "run-1", "name": "modulo-hits", "claim": "Nine in ten.",
              "prediction": { "metric": "accuracy", "operator": ">=", "threshold": "0.8" },
              "run": "run_12", "verdict": "refuted", "result": { "accuracy": "0.75" },
              "durationMs": 1200, "codePath": "experiments/modulo-hits" },
            { "runId": "run-1", "name": "still-going", "claim": "It ends.",
              "prediction": { "metric": "s", "operator": "<", "threshold": "1" },
              "run": null, "verdict": null, "result": {}, "durationMs": null, "codePath": null },
        ])
    );

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].path, "/experiments");
    assert_eq!(
        requests[0].query.as_deref(),
        Some(format!("thread_id={THREAD}&before=2026-12-10T01%3A00%3A02.5Z&limit=50").as_str())
    );
    assert_eq!(requests[0].claims["sub"], ME.to_string());
}

#[tokio::test]
async fn adds_a_result_to_a_note_and_takes_it_out_as_the_user() {
    let env = Env::start().await;

    env.harness_answers(StatusCode::OK, r#"{ "runs": [], "edited": false }"#);

    let body = json!({ "run": "run_12", "note": "K8s/Pods.md" });

    let (status, added) = env.send(Method::POST, NOTE, Some(body.clone())).await;

    let (undo_status, undone) = env
        .send(
            Method::DELETE,
            &format!("{NOTE}?run=run_12&note=K8s%2FPods.md"),
            None,
        )
        .await;

    let experiment = json!({ "edited": false });

    assert_eq!((status, &added), (StatusCode::OK, &experiment));
    assert_eq!((undo_status, &undone), (StatusCode::OK, &experiment));

    let requests = env.harness.requests();

    assert_eq!(requests[0].path, "/experiments/modulo-hits/note");
    assert_eq!(requests[0].body, Some(body));
    assert_eq!(requests[1].path, "/experiments/modulo-hits/note");
    assert_eq!(
        requests[1].query.as_deref(),
        Some("run=run_12&note=K8s%2FPods.md")
    );
    assert_eq!(requests[1].claims["sub"], ME.to_string());
}

#[tokio::test]
async fn says_why_a_note_or_the_experiments_could_not_be_changed_or_loaded() {
    let env = Env::start().await;
    let body = json!({ "run": "run_12", "note": "K8s/Pods.md" });

    for (harness, status, code) in [
        (StatusCode::NOT_FOUND, StatusCode::NOT_FOUND, "not_found"),
        (StatusCode::CONFLICT, StatusCode::CONFLICT, "result_edited"),
        (
            StatusCode::UNPROCESSABLE_ENTITY,
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
        ),
        (
            StatusCode::SERVICE_UNAVAILABLE,
            StatusCode::BAD_GATEWAY,
            "note_not_changed",
        ),
    ] {
        env.harness_answers(harness, "{}");

        for (method, path, body) in [
            (Method::POST, NOTE.to_owned(), Some(body.clone())),
            (
                Method::DELETE,
                format!("{NOTE}?run=run_12&note=K8s%2FPods.md"),
                None,
            ),
        ] {
            let (answered, answer) = env.send(method, &path, body).await;

            assert_eq!((answered, &answer["code"]), (status, &json!(code)));
        }
    }

    env.harness_answers(StatusCode::INTERNAL_SERVER_ERROR, "Traceback");
    let path = format!("/api/experiments?threadId={THREAD}");
    let (status, answer) = env.send(Method::GET, &path, None).await;

    assert_eq!(
        (status, &answer["code"]),
        (StatusCode::BAD_GATEWAY, &json!("experiments_not_loaded"))
    );
}

#[tokio::test]
async fn never_asks_the_harness_for_a_name_that_leaves_the_experiments_route() {
    let env = Env::start().await;

    let (status, answer) = env
        .send(
            Method::DELETE,
            "/api/experiments/x%2F..%2F..%2Fpreferences%3F/note?run=run_12&note=K8s%2FPods.md",
            None,
        )
        .await;

    assert_eq!(
        (status, &answer["code"]),
        (StatusCode::NOT_FOUND, &json!("not_found"))
    );
    assert!(env.harness.requests().is_empty());
}
