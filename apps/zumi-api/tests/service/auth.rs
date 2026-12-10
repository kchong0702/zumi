use std::{sync::Arc, time::Duration};

use reqwest::{Method, StatusCode, header::HeaderMap};
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use uuid::Uuid;
use zumi_api::{RUN_ID, schema::Schema};

use crate::fakes::{self, FakeKeycloak, FakeProviders, REDIRECT_URI, claims};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const NEVER_SIGNED_IN: Uuid = Uuid::from_u128(3);
const RUN: Uuid = Uuid::from_u128(21);

struct Api {
    keycloak: Arc<FakeKeycloak>,
    providers: Arc<FakeProviders>,
    address: String,
    db: PgPool,
}

impl Api {
    async fn start(options: PgConnectOptions) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let providers = FakeProviders::start().await;
        let schema = Schema::connect(options.clone(), "zumi_api", Duration::from_secs(5));
        schema.migrate().await.unwrap();
        let router = zumi_api::app(
            fakes::config(
                &keycloak,
                "http://127.0.0.1:9",
                fakes::search(&providers.url),
            ),
            schema.pool(),
        )
        .unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        Self {
            keycloak,
            providers,
            address,
            db: PgPoolOptions::new().connect_with(options).await.unwrap(),
        }
    }

    async fn send(
        &self,
        method: Method,
        path: &str,
        bearer: Option<&str>,
        body: Option<Value>,
    ) -> (StatusCode, HeaderMap, Value) {
        let mut request =
            reqwest::Client::new().request(method, format!("http://{}{path}", self.address));
        if let Some(bearer) = bearer {
            request = request.bearer_auth(bearer);
        }
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request.send().await.unwrap();
        let status = response.status();
        let headers = response.headers().clone();
        let text = response.text().await.unwrap();
        (
            status,
            headers,
            serde_json::from_str(&text).unwrap_or(Value::Null),
        )
    }

    async fn sign_in(&self, user: Uuid) -> Value {
        let (code, verifier) = self.keycloak.authorize(user);
        let (status, _, body) = self
            .send(
                Method::POST,
                "/api/auth/session",
                None,
                Some(
                    json!({ "code": code, "codeVerifier": verifier, "redirectUri": REDIRECT_URI }),
                ),
            )
            .await;
        assert_eq!(status, StatusCode::OK, "{body}");
        body
    }

    async fn app_token(&self, session_token: &str) -> (StatusCode, Value) {
        let (status, _, body) = self
            .send(Method::POST, "/api/auth/token", Some(session_token), None)
            .await;
        (status, body)
    }

    async fn start_run(&self, user: Uuid, run: Uuid, agent: &str) -> (StatusCode, Value) {
        let (status, _, body) = self
            .send(
                Method::PUT,
                &format!("/api/runs/{run}"),
                Some(&self.keycloak.app_token(user, |_| {})),
                Some(json!({ "agent": agent })),
            )
            .await;
        (status, body)
    }

    async fn run_token(&self, caller: &str, run: Uuid, user: Uuid) -> (StatusCode, Value) {
        let (status, _, body) = self
            .send(
                Method::POST,
                "/api/run-tokens",
                Some(caller),
                Some(json!({ "runId": run, "userId": user })),
            )
            .await;
        (status, body)
    }

    async fn end_run(&self, caller: &str, run: Uuid) -> StatusCode {
        self.send(
            Method::DELETE,
            &format!("/api/runs/{run}"),
            Some(caller),
            None,
        )
        .await
        .0
    }

    fn harness(&self) -> String {
        self.keycloak.client_token("zumi-harness")
    }
}

#[sqlx::test(migrations = false)]
async fn signs_in_and_hands_out_app_tokens_without_the_hub_audience(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;

    let signed_in = api.sign_in(ME).await;
    let (status, refreshed) = api
        .app_token(signed_in["sessionToken"].as_str().unwrap())
        .await;

    assert_eq!(signed_in["expiresIn"], 300);
    assert_eq!(status, StatusCode::OK, "{refreshed}");
    for token in [&signed_in["accessToken"], &refreshed["accessToken"]] {
        let claims = claims(token.as_str().unwrap());
        assert_eq!(claims["aud"], json!(["zumi-channel", "zumi-api"]));
        assert_eq!(claims["sub"], ME.to_string());
    }
    assert_eq!(api.keycloak.scopes_asked(), ["openid app", "openid app"]);
    let (ciphertext, token_hash): (Vec<u8>, Vec<u8>) = sqlx::query_as(
        "SELECT ciphertext, token_hash FROM zumi_api.offline_tokens \
         JOIN zumi_api.app_sessions USING (user_id) WHERE user_id = $1",
    )
    .bind(ME)
    .fetch_one(&api.db)
    .await
    .unwrap();
    assert!(!String::from_utf8_lossy(&ciphertext).contains("offline-"));
    assert_ne!(
        token_hash,
        signed_in["sessionToken"].as_str().unwrap().as_bytes()
    );
}

#[sqlx::test(migrations = false)]
async fn refuses_a_sign_in_keycloak_refuses_or_that_is_malformed(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let (code, verifier) = api.keycloak.authorize(ME);
    let (online, online_verifier) = api.keycloak.authorize_scope(ME, "openid app search browse");
    let (no_browse, no_browse_verifier) = api
        .keycloak
        .authorize_scope(ME, "openid offline_access app search");

    for (case, body, expected, code_name) in [
        (
            "a sign-in without offline_access",
            json!({ "code": online, "codeVerifier": online_verifier, "redirectUri": REDIRECT_URI }),
            StatusCode::UNAUTHORIZED,
            "invalid_grant",
        ),
        (
            "a sign-in without a scope an agent needs",
            json!({ "code": no_browse, "codeVerifier": no_browse_verifier, "redirectUri": REDIRECT_URI }),
            StatusCode::UNAUTHORIZED,
            "invalid_grant",
        ),
        (
            "the wrong verifier",
            json!({ "code": code, "codeVerifier": "wrong", "redirectUri": REDIRECT_URI }),
            StatusCode::UNAUTHORIZED,
            "invalid_grant",
        ),
        (
            "a used code",
            json!({ "code": code, "codeVerifier": verifier, "redirectUri": REDIRECT_URI }),
            StatusCode::UNAUTHORIZED,
            "invalid_grant",
        ),
        (
            "no verifier",
            json!({ "code": code, "redirectUri": REDIRECT_URI }),
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
        ),
    ] {
        let (status, _, body) = api
            .send(Method::POST, "/api/auth/session", None, Some(body))
            .await;

        assert_eq!(status, expected, "{case}");
        assert_eq!(body["code"], code_name, "{case}");
    }
    let stored: i64 = sqlx::query_scalar("SELECT count(*) FROM zumi_api.offline_tokens")
        .fetch_one(&api.db)
        .await
        .unwrap();
    assert_eq!(stored, 0);
}

#[sqlx::test(migrations = false)]
async fn revokes_the_offline_token_of_a_sign_in_it_refuses(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let (no_browse, no_browse_verifier) = api
        .keycloak
        .authorize_scope(ME, "openid offline_access app search");
    let (disabled, disabled_verifier) = api.keycloak.authorize(SOMEONE_ELSE);
    api.keycloak.disable(SOMEONE_ELSE);

    for (case, code, verifier, revoked) in [
        (
            "a sign-in without a scope an agent needs",
            no_browse,
            no_browse_verifier,
            1,
        ),
        (
            "a user Keycloak no longer refreshes",
            disabled,
            disabled_verifier,
            2,
        ),
    ] {
        let (status, _, body) = api
            .send(
                Method::POST,
                "/api/auth/session",
                None,
                Some(
                    json!({ "code": code, "codeVerifier": verifier, "redirectUri": REDIRECT_URI }),
                ),
            )
            .await;

        assert_eq!(status, StatusCode::UNAUTHORIZED, "{case}");
        assert_eq!(body["code"], "invalid_grant", "{case}");
        assert_eq!(api.keycloak.revoked().len(), revoked, "{case}");
    }
    assert_eq!(api.keycloak.revoked()[1], api.keycloak.refreshed_with()[0]);
}

#[sqlx::test(migrations = false)]
async fn a_new_sign_in_replaces_the_offline_token_and_revokes_the_old_one(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;

    let first = api.sign_in(ME).await;
    let second = api.sign_in(ME).await;

    assert_eq!(api.keycloak.revoked().len(), 1);
    let stored: i64 = sqlx::query_scalar("SELECT count(*) FROM zumi_api.offline_tokens")
        .fetch_one(&api.db)
        .await
        .unwrap();
    assert_eq!(stored, 1);
    for session in [&first, &second] {
        let (status, body) = api
            .app_token(session["sessionToken"].as_str().unwrap())
            .await;
        assert_eq!(status, StatusCode::OK, "{body}");
    }
}

#[sqlx::test(migrations = false)]
async fn asks_the_app_to_sign_in_again_once_its_session_or_access_ends(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let expired = api.sign_in(ME).await;
    sqlx::query("UPDATE zumi_api.app_sessions SET expires_at = now() - interval '1 second'")
        .execute(&api.db)
        .await
        .unwrap();
    let signed_out = api.sign_in(ME).await;
    let signed_out = signed_out["sessionToken"].as_str().unwrap();
    let (status, _, _) = api
        .send(Method::POST, "/api/auth/logout", Some(signed_out), None)
        .await;
    assert_eq!(status, StatusCode::NO_CONTENT);
    let disabled = api.sign_in(SOMEONE_ELSE).await;
    api.keycloak.disable(SOMEONE_ELSE);

    for (case, session) in [
        ("an unknown session", "not-a-session"),
        (
            "an expired session",
            expired["sessionToken"].as_str().unwrap(),
        ),
        ("a signed-out session", signed_out),
        (
            "a disabled user",
            disabled["sessionToken"].as_str().unwrap(),
        ),
    ] {
        let (status, body) = api.app_token(session).await;

        assert_eq!(status, StatusCode::UNAUTHORIZED, "{case}");
        assert_eq!(body["code"], "unauthorized", "{case}");
    }
    let (status, _, _) = api.send(Method::POST, "/api/auth/token", None, None).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[sqlx::test(migrations = false)]
async fn keeps_a_session_that_is_used_within_its_idle_time_past_its_first_expiry(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let signed_in = api.sign_in(ME).await;
    let session = signed_in["sessionToken"].as_str().unwrap();
    let twenty_days_pass =
        "UPDATE zumi_api.app_sessions SET expires_at = expires_at - interval '20 days'";

    sqlx::query(twenty_days_pass)
        .execute(&api.db)
        .await
        .unwrap();
    let (used, body) = api.app_token(session).await;
    assert_eq!(used, StatusCode::OK, "{body}");
    sqlx::query(twenty_days_pass)
        .execute(&api.db)
        .await
        .unwrap();
    let (status, body) = api.app_token(session).await;

    assert_eq!(status, StatusCode::OK, "{body}");
}

#[sqlx::test(migrations = false)]
async fn starts_each_run_once_for_its_user_with_the_agent_scope(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.sign_in(SOMEONE_ELSE).await;
    let sothoth_run = Uuid::from_u128(22);

    for (case, user, run, agent, expected, code) in [
        ("a new run", ME, RUN, "zumi", StatusCode::NO_CONTENT, None),
        (
            "the same run again",
            ME,
            RUN,
            "zumi",
            StatusCode::NO_CONTENT,
            None,
        ),
        (
            "another user's run",
            SOMEONE_ELSE,
            RUN,
            "zumi",
            StatusCode::NOT_FOUND,
            Some("not_found"),
        ),
        (
            "an unknown agent",
            ME,
            Uuid::from_u128(23),
            "laya",
            StatusCode::NOT_FOUND,
            Some("not_found"),
        ),
        (
            "a user who never signed in",
            NEVER_SIGNED_IN,
            Uuid::from_u128(24),
            "zumi",
            StatusCode::CONFLICT,
            Some("sign_in_needed"),
        ),
        (
            "a sothoth run",
            ME,
            sothoth_run,
            "sothoth",
            StatusCode::NO_CONTENT,
            None,
        ),
    ] {
        let (status, body) = api.start_run(user, run, agent).await;

        assert_eq!(status, expected, "{case}: {body}");
        if let Some(code) = code {
            assert_eq!(body["code"], code, "{case}");
        }
    }
    let runs: Vec<(Uuid, Uuid, String, String)> =
        sqlx::query_as("SELECT id, user_id, agent, scope FROM zumi_api.runs ORDER BY id")
            .fetch_all(&api.db)
            .await
            .unwrap();
    assert_eq!(
        runs,
        [
            (RUN, ME, "zumi".into(), "search".into()),
            (sothoth_run, ME, "sothoth".into(), "search browse".into()),
        ]
    );
}

#[sqlx::test(migrations = false)]
async fn gives_the_harness_a_run_token_with_only_the_run_scope_long_after_the_user_token(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.start_run(ME, RUN, "sothoth").await;

    let (status, body) = api.run_token(&api.harness(), RUN, ME).await;

    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(body["scope"], "search browse");
    assert_eq!(body["expiresIn"], 300);
    let claims = claims(body["accessToken"].as_str().unwrap());
    assert_eq!(claims["aud"], "zumi-hub");
    assert_eq!(claims["sub"], ME.to_string());
    assert_eq!(
        api.keycloak.scopes_asked().last().unwrap(),
        "openid search browse"
    );
}

#[sqlx::test(migrations = false)]
async fn refreshes_with_the_offline_token_keycloak_handed_back_last(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let session_token = api.sign_in(ME).await["sessionToken"]
        .as_str()
        .unwrap()
        .to_owned();
    api.start_run(ME, RUN, "zumi").await;

    let (app_status, _) = api.app_token(&session_token).await;
    let (run_status, _) = api.run_token(&api.harness(), RUN, ME).await;
    let (again_status, _) = api.app_token(&session_token).await;

    assert_eq!([app_status, run_status, again_status], [StatusCode::OK; 3]);
    let used = api.keycloak.refreshed_with();
    let last = &used[used.len() - 3..];
    assert!(
        last[0] != last[1] && last[1] != last[2] && last[0] != last[2],
        "{used:?}"
    );
}

#[sqlx::test(migrations = false)]
async fn refuses_run_tokens_to_other_callers_and_for_ended_runs_or_access(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.sign_in(SOMEONE_ELSE).await;
    let (ended, old, disabled) = (
        Uuid::from_u128(22),
        Uuid::from_u128(23),
        Uuid::from_u128(24),
    );
    for run in [RUN, ended, old] {
        api.start_run(ME, run, "zumi").await;
    }
    api.start_run(SOMEONE_ELSE, disabled, "zumi").await;
    assert_eq!(
        api.end_run(&api.harness(), ended).await,
        StatusCode::NO_CONTENT
    );
    assert_eq!(
        api.end_run(&api.harness(), ended).await,
        StatusCode::NO_CONTENT
    );
    sqlx::query("UPDATE zumi_api.runs SET created_at = now() - interval '2 hours' WHERE id = $1")
        .bind(old)
        .execute(&api.db)
        .await
        .unwrap();
    api.keycloak.disable(SOMEONE_ELSE);
    let harness = api.harness();
    let channel = api.keycloak.client_token("zumi-channel");
    let user = api.keycloak.app_token(ME, |_| {});

    for (case, caller, run, owner, expected, code) in [
        (
            "a user's token",
            user.as_str(),
            RUN,
            ME,
            StatusCode::FORBIDDEN,
            "forbidden",
        ),
        (
            "another service account",
            channel.as_str(),
            RUN,
            ME,
            StatusCode::FORBIDDEN,
            "forbidden",
        ),
        (
            "an unknown run",
            harness.as_str(),
            Uuid::from_u128(99),
            ME,
            StatusCode::NOT_FOUND,
            "not_found",
        ),
        (
            "another user's run",
            harness.as_str(),
            RUN,
            SOMEONE_ELSE,
            StatusCode::NOT_FOUND,
            "not_found",
        ),
        (
            "an ended run",
            harness.as_str(),
            ended,
            ME,
            StatusCode::CONFLICT,
            "run_ended",
        ),
        (
            "a run older than runs.max_age",
            harness.as_str(),
            old,
            ME,
            StatusCode::CONFLICT,
            "run_ended",
        ),
        (
            "a disabled user",
            harness.as_str(),
            disabled,
            SOMEONE_ELSE,
            StatusCode::FORBIDDEN,
            "agent_access_ended",
        ),
    ] {
        let (status, body) = api.run_token(caller, run, owner).await;

        assert_eq!(status, expected, "{case}: {body}");
        assert_eq!(body["code"], code, "{case}");
    }
    let (status, _, _) = api
        .send(
            Method::POST,
            "/api/run-tokens",
            None,
            Some(json!({ "runId": RUN, "userId": ME })),
        )
        .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    assert_eq!(api.end_run(&user, RUN).await, StatusCode::FORBIDDEN);
}

#[sqlx::test(migrations = false)]
async fn a_run_token_searches_at_the_hub_until_the_run_ends(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.start_run(ME, RUN, "zumi").await;
    let (_, token) = api.run_token(&api.harness(), RUN, ME).await;
    let token = token["accessToken"].as_str().unwrap().to_owned();
    let search = || async {
        let response = reqwest::Client::new()
            .post(format!("http://{}/api/mcp", api.address))
            .header("accept", "application/json, text/event-stream")
            .header(RUN_ID, RUN.to_string())
            .bearer_auth(&token)
            .json(&json!({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": { "name": "web_search", "arguments": { "query": "engine" } },
            }))
            .send()
            .await
            .unwrap();
        (response.status(), response.json::<Value>().await.unwrap())
    };

    let (status, searched) = search().await;
    api.end_run(&api.harness(), RUN).await;
    let (after_end, refused) = search().await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(searched["result"]["isError"], false, "{searched}");
    assert_eq!(after_end, StatusCode::FORBIDDEN);
    assert_eq!(refused["code"], "run_ended");
    assert_eq!(
        api.providers.asked_providers().len(),
        5,
        "{:?}",
        api.providers.asked_providers()
    );
}
