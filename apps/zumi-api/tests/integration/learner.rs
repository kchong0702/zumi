use std::{sync::Arc, time::Duration};

use reqwest::{Method, Response, StatusCode};
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use uuid::Uuid;
use zumi_api::{background::Background, db};

use crate::common::{self, FakeHarness, FakeKeycloak};

pub const ME: Uuid = Uuid::from_u128(1);
const QUIZ: Uuid = Uuid::from_u128(30);
const THREAD: Uuid = Uuid::from_u128(10);

pub struct Env {
    pub keycloak: Arc<FakeKeycloak>,
    pub harness: Arc<FakeHarness>,
    pub address: String,
    pub background: Background,
}

impl Env {
    async fn serve(pool: PgPool) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let harness = FakeHarness::start(Vec::new(), Vec::new()).await;

        let config = common::config(
            &keycloak,
            &harness.url,
            common::search("http://127.0.0.1:9"),
        );

        let background = Background::default();
        let router = common::router_with(config, pool, &background).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        Self {
            keycloak,
            harness,
            address,
            background,
        }
    }

    pub async fn start() -> Self {
        Self::serve(db::connect(
            "postgresql://localhost/unused".parse().unwrap(),
            "zumi_api",
            Duration::from_secs(1),
        ))
        .await
    }

    pub async fn with_database(options: PgConnectOptions) -> Self {
        let pool = db::connect(options, "zumi_api", Duration::from_secs(5));
        db::migrate(&pool, "zumi_api").await.unwrap();

        Self::serve(pool).await
    }

    pub fn harness_answers(&self, status: StatusCode, body: &'static str) {
        *self.harness.answer.lock().unwrap() = Some((status, body));
    }

    pub async fn respond(&self, method: Method, path: &str, body: Option<Value>) -> Response {
        let mut request = reqwest::Client::new()
            .request(method, format!("http://{}{path}", self.address))
            .bearer_auth(self.keycloak.app_token(ME, |_| {}));

        if let Some(body) = body {
            request = request.json(&body);
        }

        request.send().await.unwrap()
    }

    pub async fn send(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> (StatusCode, Value) {
        let response = self.respond(method, path, body).await;

        (response.status(), response.json().await.unwrap())
    }

    async fn answer(&self, quiz: &str, answers: Value) -> (StatusCode, Value) {
        self.send(
            Method::POST,
            &format!("/api/quizzes/{quiz}/answers"),
            Some(answers),
        )
        .await
    }
}

#[tokio::test]
async fn lists_how_well_the_user_knows_each_topic() {
    let env = Env::start().await;

    env.harness_answers(
        StatusCode::OK,
        r#"[{ "topic": "Pods", "level": "fading", "repeat": null, "explained": false }]"#,
    );

    let (status, topics) = env.send(Method::GET, "/api/topics", None).await;

    assert_eq!(status, StatusCode::OK, "{topics}");
    assert_eq!(topics, json!([{ "topic": "Pods", "level": "fading" }]));

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].path, "/learner/topics");
    assert_eq!(
        (&requests[0].claims["aud"], &requests[0].claims["sub"]),
        (&json!("zumi-harness"), &json!(ME.to_string())),
    );
}

#[tokio::test]
async fn lists_a_chats_quizzes_without_anything_else_the_harness_adds() {
    let env = Env::start().await;

    env.harness_answers(
        StatusCode::OK,
        r#"[{ "id": "00000000-0000-0000-0000-00000000001e", "runId": "run-1", "topic": "Pods",
              "check": false, "level": null, "questions": [
              { "question": "What does a pod run?", "options": ["VMs", "Containers"], "correct": 2,
                "answer": { "choice": 2, "text": null, "right": true, "reason": "Right." } },
              { "question": "Why pods?", "options": [], "reference": "To group.", "answer": null }] }]"#,
    );

    let (status, quizzes) = env
        .send(
            Method::GET,
            &format!("/api/quizzes?threadId={THREAD}"),
            None,
        )
        .await;

    assert_eq!(status, StatusCode::OK, "{quizzes}");
    assert_eq!(
        quizzes,
        json!([{ "id": QUIZ, "runId": "run-1", "topic": "Pods", "check": false, "level": null,
            "questions": [
                { "question": "What does a pod run?", "options": ["VMs", "Containers"],
                  "answer": { "choice": 2, "text": null, "right": true, "reason": "Right." } },
                { "question": "Why pods?", "options": [], "answer": null },
            ] }])
    );

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].path, "/learner/quizzes");
    assert_eq!(
        requests[0].query.as_deref(),
        Some(format!("thread_id={THREAD}").as_str())
    );
    assert_eq!(requests[0].claims["sub"], ME.to_string());
}

#[sqlx::test(migrations = false)]
async fn records_an_answer_to_a_quick_check_as_the_user(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let env = Env::with_database(options).await;
    let marks = r#"[{ "question": 1, "right": true, "reason": "Right." }]"#;
    env.harness_answers(StatusCode::OK, marks);

    let (status, answered) = env
        .answer(&QUIZ.to_string(), json!([{ "question": 1, "choice": 2 }]))
        .await;

    assert_eq!(status, StatusCode::OK, "{answered}");
    assert_eq!(answered, serde_json::from_str::<Value>(marks).unwrap());

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].path, format!("/learner/quizzes/{QUIZ}/answers"));
    assert_eq!(requests[0].query.as_deref(), Some("dailyLimit=5.0"));
    assert_eq!(
        requests[0].body,
        Some(json!([{ "question": 1, "choice": 2 }]))
    );
    assert_eq!(requests[0].claims["sub"], ME.to_string());
}

#[sqlx::test(migrations = false)]
async fn passes_on_an_answer_in_the_users_own_words(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::with_database(options.clone()).await;

    let db = PgPoolOptions::new().connect_with(options).await.unwrap();

    sqlx::query("INSERT INTO zumi_api.preferences (user_id, daily_limit) VALUES ($1, 2.5)")
        .bind(ME)
        .execute(&db)
        .await
        .unwrap();

    env.harness_answers(
        StatusCode::OK,
        r#"[{ "question": 2, "right": false, "reason": "It names no container." }]"#,
    );

    let answers = json!([{ "question": 2, "text": "To group things" }]);

    let (status, answered) = env.answer(&QUIZ.to_string(), answers.clone()).await;

    assert_eq!(status, StatusCode::OK, "{answered}");
    assert_eq!(env.harness.requests()[0].body, Some(answers));
    assert_eq!(
        env.harness.requests()[0].query.as_deref(),
        Some("dailyLimit=2.5")
    );
}

#[sqlx::test(migrations = false)]
async fn refuses_an_answer_it_cannot_record(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::with_database(options).await;
    let quiz = QUIZ.to_string();
    let answers = json!([{ "question": 1, "choice": 1 }]);

    let no_quiz = env.answer("..%2F..%2Fpreferences", answers.clone()).await;
    let no_choice = env.answer(&quiz, json!([{ "question": 1 }])).await;

    assert!(env.harness.requests().is_empty());

    assert_eq!(no_quiz.0, StatusCode::NOT_FOUND);
    assert_eq!(no_choice.0, StatusCode::UNPROCESSABLE_ENTITY);

    for (harness, expected, code) in [
        (StatusCode::NOT_FOUND, StatusCode::NOT_FOUND, "not_found"),
        (
            StatusCode::CONFLICT,
            StatusCode::CONFLICT,
            "already_answered",
        ),
        (
            StatusCode::PAYMENT_REQUIRED,
            StatusCode::PAYMENT_REQUIRED,
            "daily_limit_reached",
        ),
        (
            StatusCode::UNPROCESSABLE_ENTITY,
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
        ),
        (
            StatusCode::INTERNAL_SERVER_ERROR,
            StatusCode::BAD_GATEWAY,
            "answers_not_recorded",
        ),
    ] {
        env.harness_answers(harness, "{}");

        let (status, answer) = env.answer(&quiz, answers.clone()).await;

        assert_eq!((status, &answer["code"]), (expected, &json!(code)));
    }
}

#[tokio::test]
async fn answers_502_for_topics_and_quizzes_when_the_harness_fails() {
    let env = Env::start().await;
    env.harness_answers(StatusCode::INTERNAL_SERVER_ERROR, "Traceback");

    for (path, code) in [
        ("/api/topics".to_owned(), "topics_not_loaded"),
        (
            format!("/api/quizzes?threadId={THREAD}"),
            "quizzes_not_loaded",
        ),
    ] {
        let (status, answer) = env.send(Method::GET, &path, None).await;

        assert_eq!(
            (status, &answer["code"]),
            (StatusCode::BAD_GATEWAY, &json!(code))
        );
    }
}
