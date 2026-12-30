use std::{sync::atomic::Ordering, time::Duration};

use reqwest::{
    Method, StatusCode,
    header::{CONTENT_TYPE, RETRY_AFTER},
};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use uuid::Uuid;

use crate::learner::Env;

const ME: Uuid = Uuid::from_u128(1);
const THREAD: Uuid = Uuid::from_u128(10);
const RUNS: &str = "/api/experiments/modulo-hits/runs";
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

    let experiment = r#"{ "runs": [], "scriptPath": "score.py", "output": "", "edited": false,
                          "editedFiles": [] }"#;

    env.harness_answers(StatusCode::OK, experiment);

    let body = json!({ "run": "run_12", "note": "K8s/Pods.md" });

    let (status, added) = env.send(Method::POST, NOTE, Some(body.clone())).await;

    let (undo_status, undone) = env
        .send(
            Method::DELETE,
            &format!("{NOTE}?run=run_12&note=K8s%2FPods.md"),
            None,
        )
        .await;

    let experiment: Value = serde_json::from_str(experiment).unwrap();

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

#[tokio::test]
async fn shows_an_experiments_runs_and_what_the_user_edited() {
    let env = Env::start().await;

    env.harness_answers(
        StatusCode::OK,
        r#"{ "runs": [
              { "run": "run_13", "name": "modulo-hits", "claim": "Nine in ten.",
                "prediction": "accuracy >= 0.8", "verdict": "failed", "result": {},
                "error": "Traceback", "startedBy": "user", "startedAt": "2026-12-23T10:00:00Z",
                "durationMs": 1200, "exitCode": 1, "codePath": "experiments/modulo-hits",
                "codeSha256": "ab", "changedFiles": ["score.py"] },
              { "run": "run_12", "name": "modulo-hits", "claim": "Nine in ten.",
                "prediction": "accuracy >= 0.8", "verdict": "supported",
                "result": { "accuracy": "0.9" }, "error": null, "startedBy": "agent",
                "startedAt": "2026-12-22T10:00:00Z", "durationMs": 900, "exitCode": 0,
                "codePath": "experiments/modulo-hits", "codeSha256": "cd", "changedFiles": [] }],
             "scriptPath": "score.py", "output": "scored 180\n", "edited": true, "editedFiles": ["score.py"] }"#,
    );

    let (status, experiment) = env
        .send(Method::GET, "/api/experiments/modulo-hits", None)
        .await;

    assert_eq!(status, StatusCode::OK, "{experiment}");
    assert_eq!(
        experiment,
        json!({
            "runs": [
                { "run": "run_13", "claim": "Nine in ten.", "verdict": "failed", "result": {},
                  "startedBy": "user", "startedAt": "2026-12-23T10:00:00Z", "durationMs": 1200,
                  "exitCode": 1, "changedFiles": ["score.py"] },
                { "run": "run_12", "claim": "Nine in ten.", "verdict": "supported",
                  "result": { "accuracy": "0.9" }, "startedBy": "agent",
                  "startedAt": "2026-12-22T10:00:00Z", "durationMs": 900, "exitCode": 0,
                  "changedFiles": [] },
            ],
            "scriptPath": "score.py", "output": "scored 180\n", "edited": true, "editedFiles": ["score.py"],
        })
    );

    let requests = env.harness.requests();

    assert_eq!(requests[0].path, "/experiments/modulo-hits");
    assert_eq!(requests[0].claims["sub"], ME.to_string());
}

#[sqlx::test(migrations = false)]
async fn streams_a_rerun_as_it_happens_and_stops_it_when_the_app_leaves(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::with_database(options).await;

    let mut response = env.respond(Method::POST, RUNS, None).await;
    let first = response.chunk().await.unwrap().unwrap();

    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(response.headers()[CONTENT_TYPE], "text/event-stream");
    assert_eq!(first, "event: started\n\n");
    assert_eq!(
        env.harness.requests()[0].path,
        "/experiments/modulo-hits/runs"
    );
    assert_eq!(
        env.harness.requests()[0].query.as_deref(),
        Some("dailyLimit=5.0")
    );
    assert_eq!(env.harness.requests()[0].claims["sub"], ME.to_string());
    assert!(!env.harness.run_stopped.load(Ordering::SeqCst));

    drop(response);

    tokio::time::timeout(Duration::from_secs(5), async {
        while !env.harness.run_stopped.load(Ordering::SeqCst) {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("the run stops");
}

#[sqlx::test(migrations = false)]
async fn ends_a_rerun_still_streaming_when_the_service_stops(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::with_database(options).await;

    let mut response = env.respond(Method::POST, RUNS, None).await;
    response.chunk().await.unwrap().unwrap();

    env.background.shutdown().await;

    let rest = tokio::time::timeout(Duration::from_secs(5), response.chunk())
        .await
        .expect("the stream ends");

    assert_eq!(rest.unwrap(), None);
}

#[sqlx::test(migrations = false)]
async fn says_why_an_experiment_could_not_be_run_again(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::with_database(options).await;

    for (harness, status, code, retry_after) in [
        (
            StatusCode::TOO_MANY_REQUESTS,
            StatusCode::TOO_MANY_REQUESTS,
            "too_many_runs",
            Some("5"),
        ),
        (
            StatusCode::PAYMENT_REQUIRED,
            StatusCode::PAYMENT_REQUIRED,
            "daily_limit_reached",
            None,
        ),
        (
            StatusCode::NOT_FOUND,
            StatusCode::NOT_FOUND,
            "not_found",
            None,
        ),
        (
            StatusCode::SERVICE_UNAVAILABLE,
            StatusCode::BAD_GATEWAY,
            "experiment_not_run",
            None,
        ),
    ] {
        env.harness_answers(harness, "{}");
        let response = env.respond(Method::POST, RUNS, None).await;

        let waits = response
            .headers()
            .get(RETRY_AFTER)
            .map(|after| after.to_str().unwrap().to_owned());

        assert_eq!((response.status(), waits.as_deref()), (status, retry_after));
        assert_eq!(
            response.json::<serde_json::Value>().await.unwrap()["code"],
            code
        );
    }
}
