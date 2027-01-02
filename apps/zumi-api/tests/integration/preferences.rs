use std::{sync::Arc, time::Duration};

use reqwest::{Method, StatusCode};
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use uuid::Uuid;
use zumi_api::db;

use crate::common::{self, FakeKeycloak};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);

fn defaults() -> Value {
    json!({
        "approvals": "auto",
        "followUp": "queue",
        "capabilitiesOff": [],
        "alwaysAllowedTools": [],
        "dailyLimit": 5.0,
    })
}

struct Api {
    keycloak: Arc<FakeKeycloak>,
    address: String,
}

impl Api {
    async fn serve(pool: PgPool) -> Self {
        let keycloak = FakeKeycloak::start().await;

        let config = common::config(
            &keycloak,
            "http://127.0.0.1:9",
            common::search("http://127.0.0.1:9"),
        );

        let router = common::router(config, pool).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        Self { keycloak, address }
    }

    async fn start(options: PgConnectOptions) -> (Self, PgPool) {
        let pool = db::connect(options.clone(), "zumi_api", Duration::from_secs(5));
        db::migrate(&pool, "zumi_api").await.unwrap();
        let db = PgPoolOptions::new().connect_with(options).await.unwrap();

        (Self::serve(pool).await, db)
    }

    async fn send_with(
        &self,
        method: Method,
        path: &str,
        token: Option<&str>,
        body: Option<&str>,
    ) -> (StatusCode, Value) {
        let mut request =
            reqwest::Client::new().request(method, format!("http://{}{path}", self.address));

        if let Some(token) = token {
            request = request.bearer_auth(token);
        }

        if let Some(body) = body {
            request = request
                .header("content-type", "application/json")
                .body(body.to_owned());
        }

        let response = request.send().await.unwrap();
        let status = response.status();
        let text = response.text().await.unwrap();

        (status, serde_json::from_str(&text).unwrap_or(Value::Null))
    }

    async fn send(
        &self,
        user: Uuid,
        method: Method,
        path: &str,
        body: Option<&str>,
    ) -> (StatusCode, Value) {
        let token = self.keycloak.app_token(user, |_| {});

        self.send_with(method, path, Some(&token), body).await
    }

    async fn as_channel(&self, method: Method, path: &str) -> (StatusCode, Value) {
        let token = self.keycloak.client_token("zumi-channel");

        self.send_with(method, path, Some(&token), None).await
    }
}

async fn saved_users(db: &PgPool) -> i64 {
    sqlx::query_scalar("SELECT count(*) FROM zumi_api.preferences")
        .fetch_one(db)
        .await
        .unwrap()
}

#[sqlx::test(migrations = false)]
async fn a_new_user_gets_the_defaults_and_a_save_keeps_what_it_does_not_name(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (api, db) = Api::start(options).await;

    let before = api.send(ME, Method::GET, "/api/preferences", None).await;

    assert_eq!(before, (StatusCode::OK, defaults()));
    assert_eq!(saved_users(&db).await, 0);

    let first = api
        .send(
            ME,
            Method::PUT,
            "/api/preferences",
            Some(r#"{"approvals":"always_approve","dailyLimit":2.0}"#),
        )
        .await;

    let second = api
        .send(
            ME,
            Method::PUT,
            "/api/preferences",
            Some(r#"{"followUp":"steer","capabilitiesOff":["research","google-calendar"]}"#),
        )
        .await;

    let expected = json!({
        "approvals": "always_approve",
        "followUp": "steer",
        "capabilitiesOff": ["research", "google-calendar"],
        "alwaysAllowedTools": [],
        "dailyLimit": 2.0,
    });

    assert_eq!(first.0, StatusCode::OK);
    assert_eq!(first.1["approvals"], "always_approve");
    assert_eq!(first.1["followUp"], "queue");
    assert_eq!(second, (StatusCode::OK, expected.clone()));
    assert_eq!(
        api.send(ME, Method::GET, "/api/preferences", None).await,
        (StatusCode::OK, expected)
    );
    assert_eq!(
        api.send(SOMEONE_ELSE, Method::GET, "/api/preferences", None)
            .await,
        (StatusCode::OK, defaults())
    );
    assert_eq!(saved_users(&db).await, 1);
}

#[sqlx::test(migrations = false)]
async fn refuses_preferences_it_cannot_accept_and_saves_nothing(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (api, db) = Api::start(options).await;

    let too_many = json!({ "capabilitiesOff": vec!["research"; 101] }).to_string();
    let too_long = json!({ "capabilitiesOff": ["x".repeat(101)] }).to_string();

    for body in [
        r#"{"followUp":"now"}"#,
        r#"{"approvals":"never"}"#,
        "steer",
        r#"{"dailyLimit":0}"#,
        r#"{"dailyLimit":-1}"#,
        r#"{"capabilitiesOff":[""]}"#,
        &too_many,
        &too_long,
    ] {
        let (status, answer) = api
            .send(ME, Method::PUT, "/api/preferences", Some(body))
            .await;

        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{body}");
        assert_eq!(answer["code"], "invalid_request", "{body}");
    }

    assert_eq!(saved_users(&db).await, 0);
}

#[sqlx::test(migrations = false)]
async fn refuses_preferences_without_an_app_token(_: PgPoolOptions, options: PgConnectOptions) {
    let (api, db) = Api::start(options).await;

    let (read, _) = api
        .send_with(Method::GET, "/api/preferences", None, None)
        .await;

    let (saved, _) = api
        .send_with(
            Method::PUT,
            "/api/preferences",
            None,
            Some(r#"{"followUp":"steer"}"#),
        )
        .await;

    assert_eq!(
        (read, saved),
        (StatusCode::UNAUTHORIZED, StatusCode::UNAUTHORIZED)
    );
    assert_eq!(saved_users(&db).await, 0);
}

#[sqlx::test(migrations = false)]
async fn the_channel_service_reads_a_users_settings_or_the_defaults(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (api, _db) = Api::start(options).await;

    let default = api
        .as_channel(Method::GET, &format!("/api/users/{ME}/settings"))
        .await;

    let (_, saved) = api
        .send(
            ME,
            Method::PUT,
            "/api/preferences",
            Some(r#"{"followUp":"steer","dailyLimit":2.5}"#),
        )
        .await;

    assert_eq!(default, (StatusCode::OK, defaults()));
    assert_eq!(
        api.as_channel(Method::GET, &format!("/api/users/{ME}/settings"))
            .await,
        (StatusCode::OK, saved)
    );
    assert_eq!(
        api.as_channel(Method::GET, &format!("/api/users/{SOMEONE_ELSE}/settings"))
            .await,
        (StatusCode::OK, defaults())
    );
    assert_eq!(
        api.as_channel(Method::GET, "/api/users/me/settings")
            .await
            .0,
        StatusCode::NOT_FOUND
    );
}

#[sqlx::test(migrations = false)]
async fn the_channel_service_always_allows_a_tool_once(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (api, db) = Api::start(options).await;
    let path = format!("/api/users/{ME}/always-allowed/gmail_send_message");

    let first = api.as_channel(Method::PUT, &path).await;
    let again = api.as_channel(Method::PUT, &path).await;

    let other = api
        .as_channel(
            Method::PUT,
            &format!("/api/users/{ME}/always-allowed/google_calendar_create_event"),
        )
        .await;

    assert_eq!(first, (StatusCode::OK, json!(["gmail_send_message"])));
    assert_eq!(again, first);
    assert_eq!(
        other,
        (
            StatusCode::OK,
            json!(["gmail_send_message", "google_calendar_create_event"])
        )
    );
    assert_eq!(
        api.send(ME, Method::GET, "/api/approvals/always-allowed", None)
            .await,
        other
    );
    assert_eq!(
        api.as_channel(
            Method::PUT,
            &format!("/api/users/{ME}/always-allowed/gmail.send")
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
    assert_eq!(saved_users(&db).await, 1);
}

#[sqlx::test(migrations = false)]
async fn only_the_channel_service_reads_settings_and_always_allows(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (api, db) = Api::start(options).await;
    let harness = api.keycloak.client_token("zumi-harness");
    let app = api.keycloak.app_token(ME, |_| {});

    for (method, path) in [
        (Method::GET, format!("/api/users/{ME}/settings")),
        (
            Method::PUT,
            format!("/api/users/{ME}/always-allowed/gmail_send_message"),
        ),
    ] {
        let (status, answer) = api
            .send_with(method.clone(), &path, Some(&harness), None)
            .await;

        assert_eq!(
            (status, &answer["code"]),
            (StatusCode::FORBIDDEN, &json!("forbidden")),
            "{path}"
        );
        assert_eq!(
            api.send_with(method.clone(), &path, Some(&app), None)
                .await
                .0,
            StatusCode::FORBIDDEN,
            "{path}"
        );
        assert_eq!(
            api.send_with(method, &path, None, None).await.0,
            StatusCode::UNAUTHORIZED,
            "{path}"
        );
    }

    assert_eq!(saved_users(&db).await, 0);
}

#[sqlx::test(migrations = false)]
async fn lists_and_turns_off_what_the_user_always_allows(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (api, db) = Api::start(options).await;

    sqlx::query(
        "INSERT INTO zumi_api.preferences (user_id, approvals, always_allowed_tools) \
         VALUES ($1, 'ask', '{gmail_send_message,google_calendar_create_event}')",
    )
    .bind(ME)
    .execute(&db)
    .await
    .unwrap();

    let listed = api
        .send(ME, Method::GET, "/api/approvals/always-allowed", None)
        .await;

    let left = api
        .send(
            ME,
            Method::DELETE,
            "/api/approvals/always-allowed/gmail_send_message",
            None,
        )
        .await;

    assert_eq!(
        listed,
        (
            StatusCode::OK,
            json!(["gmail_send_message", "google_calendar_create_event"])
        )
    );
    assert_eq!(
        left,
        (StatusCode::OK, json!(["google_calendar_create_event"]))
    );
    assert_eq!(
        api.send(ME, Method::GET, "/api/preferences", None).await.1["approvals"],
        "ask"
    );
    assert_eq!(
        api.send(
            SOMEONE_ELSE,
            Method::GET,
            "/api/approvals/always-allowed",
            None
        )
        .await,
        (StatusCode::OK, json!([]))
    );
}

#[tokio::test]
async fn says_so_when_the_preferences_cannot_be_read_or_saved() {
    let unreachable = db::connect(
        "postgresql://127.0.0.1:9/unused".parse().unwrap(),
        "zumi_api",
        Duration::from_secs(1),
    );

    let api = Api::serve(unreachable).await;

    for (method, path, body, code) in [
        (Method::GET, "/api/preferences", None, "settings_not_loaded"),
        (
            Method::PUT,
            "/api/preferences",
            Some(r#"{"followUp":"steer"}"#),
            "settings_not_applied",
        ),
        (
            Method::GET,
            "/api/approvals/always-allowed",
            None,
            "approvals_not_loaded",
        ),
        (
            Method::DELETE,
            "/api/approvals/always-allowed/gmail_send_message",
            None,
            "always_allowed_not_changed",
        ),
    ] {
        let (status, answer) = api.send(ME, method, path, body).await;

        assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE, "{path}");
        assert_eq!(answer["code"], code, "{path}");
    }

    for (method, path, code) in [
        (
            Method::GET,
            format!("/api/users/{ME}/settings"),
            "settings_not_loaded",
        ),
        (
            Method::PUT,
            format!("/api/users/{ME}/always-allowed/gmail_send_message"),
            "always_allowed_not_added",
        ),
    ] {
        let (status, answer) = api.as_channel(method, &path).await;

        assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE, "{path}");
        assert_eq!(answer["code"], code, "{path}");
    }
}
