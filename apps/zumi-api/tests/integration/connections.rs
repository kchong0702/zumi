use std::{
    collections::HashMap,
    fs, io,
    sync::{Arc, Mutex},
    time::Duration,
};

use reqwest::{Method, StatusCode, Url};
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tempfile::TempDir;
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt};
use uuid::Uuid;
use zumi_api::{RUN_ID, TOOL_CALL_ID, background::Background, db};

use crate::common::{self, Acme, FakeAccounts, FakeKeycloak, HINDSIGHT_KEY};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const MY_RUN: Uuid = Uuid::from_u128(11);
const THEIR_RUN: Uuid = Uuid::from_u128(12);
const REDIRECT: &str = "http://127.0.0.1:49152";
const RECONNECT: &str =
    "Zumi can no longer use Mail. The user must reconnect it on the Skills & MCP page.";

fn server(id: &str, version: &str, url: &str, provider: &str, scope: &str) -> String {
    format!(
        "- id: {id}
  kind: mcp
  name: {}{}
  description: Reads it.
  category: Work
  version: \"{version}\"
  publisher: {provider}
  server:
    url: {url}
    provider: {provider}
    scopes: [{scope}]
    tools: [search]
  permissions:
    - kind: writes
      text: Nothing
",
        id[..1].to_uppercase(),
        &id[1..]
    )
}

struct Api {
    keycloak: Arc<FakeKeycloak>,
    accounts: Arc<FakeAccounts>,
    folder: TempDir,
    address: String,
    pool: PgPool,
    db: PgPool,
    google_client: &'static str,
    tools_max_age: Duration,
    memory: bool,
}

impl Api {
    fn catalog(&self, items: &[String]) {
        fs::write(self.folder.path().join("catalog.yaml"), items.concat()).unwrap();
    }

    async fn restart(&mut self) {
        let mut config = common::config(
            &self.keycloak,
            "http://127.0.0.1:9",
            common::search("http://127.0.0.1:9"),
        );

        config.marketplace.catalog = self.folder.path().join("catalog.yaml");
        config.connections.tools_max_age = self.tools_max_age;

        if self.memory {
            config.hindsight.url = self.accounts.url.parse().unwrap();
        }

        let google = &mut config.connections.google;
        google.client_id = self.google_client.into();
        google.client_secret = "google-secret".into();
        google.token_url = format!("{}/token", self.accounts.url).parse().unwrap();
        google.revoke_url = format!("{}/revoke", self.accounts.url).parse().unwrap();
        let mut providers = zumi_api::providers(&config.connections).unwrap();
        providers.push(Arc::new(Acme(Arc::clone(&self.accounts))));

        let router =
            zumi_api::server::build(config, self.pool.clone(), providers, &Background::default())
                .unwrap();

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        self.address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
    }

    async fn start(options: PgConnectOptions) -> Self {
        let pool = db::connect(options.clone(), "zumi_api", Duration::from_secs(5));
        db::migrate(&pool, "zumi_api").await.unwrap();
        let db = PgPoolOptions::new().connect_with(options).await.unwrap();

        sqlx::query(
            "INSERT INTO zumi_api.run_grants (id, user_id, scope) \
             VALUES ($1, $2, 'connections'), ($3, $4, 'connections')",
        )
        .bind(MY_RUN)
        .bind(ME)
        .bind(THEIR_RUN)
        .bind(SOMEONE_ELSE)
        .execute(&db)
        .await
        .unwrap();

        let mut api = Self {
            keycloak: FakeKeycloak::start().await,
            accounts: FakeAccounts::start().await,
            folder: tempfile::tempdir().unwrap(),
            address: String::new(),
            pool,
            db,
            google_client: "google-client",
            tools_max_age: Duration::from_hours(1),
            memory: false,
        };

        let url = &api.accounts.url;

        api.catalog(&[
            server("mail", "1.0", &format!("{url}/mcp/mail"), "google", "mail"),
            server(
                "day-plan",
                "1.0",
                &format!("{url}/mcp/days"),
                "google",
                "days",
            ),
            server("board", "1.0", &format!("{url}/mcp/board"), "acme", "")
                .replace("    scopes: []\n", ""),
            server("slow", "1.0", &format!("{url}/mcp/slow"), "google", "slow"),
        ]);

        api.restart().await;

        api
    }

    async fn send(
        &self,
        user: Uuid,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> (StatusCode, Value) {
        let mut request = reqwest::Client::new()
            .request(
                method,
                format!("http://{}/api/marketplace{path}", self.address),
            )
            .bearer_auth(self.keycloak.app_token(user, |_| {}));

        if let Some(body) = body {
            request = request.json(&body);
        }

        let response = request.send().await.unwrap();

        (response.status(), response.json().await.unwrap())
    }

    async fn consent(&self, id: &str) -> HashMap<String, String> {
        let (status, page) = self
            .send(
                ME,
                Method::POST,
                &format!("/{id}/authorization"),
                Some(json!({ "redirectUri": REDIRECT, "codeChallenge": "challenge", "state": "state" })),
            )
            .await;

        assert_eq!(status, StatusCode::OK, "{page}");

        let url: Url = page["url"].as_str().unwrap().parse().unwrap();

        url.query_pairs().into_owned().collect()
    }

    async fn connect(
        &self,
        user: Uuid,
        id: &str,
        account: &str,
        scopes: &str,
    ) -> (StatusCode, Value) {
        self.accounts.consents("code", account, scopes);

        self.send(
            user,
            Method::PUT,
            &format!("/{id}"),
            Some(json!({
                "version": "1.0",
                "authorization": {
                    "code": "code",
                    "codeVerifier": "the-verifier",
                    "redirectUri": REDIRECT,
                },
            })),
        )
        .await
    }

    async fn item(&self, id: &str) -> Value {
        let (_, items) = self.send(ME, Method::GET, "", None).await;

        items
            .as_array()
            .unwrap()
            .iter()
            .find(|item| item["id"] == id)
            .unwrap()
            .clone()
    }

    async fn mcp(&self, user: Uuid, scope: &str, method: &str, params: Value) -> Value {
        let run = if user == ME { MY_RUN } else { THEIR_RUN };

        reqwest::Client::new()
            .post(format!("http://{}/api/mcp", self.address))
            .header("accept", "application/json, text/event-stream")
            .header(RUN_ID, run.to_string())
            .header(TOOL_CALL_ID, "call")
            .bearer_auth(self.keycloak.run_token(user, scope))
            .json(&json!({ "jsonrpc": "2.0", "id": 1, "method": method, "params": params }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap()
    }

    async fn tools(&self, user: Uuid, scope: &str) -> Vec<Value> {
        let listed = self.mcp(user, scope, "tools/list", json!({})).await;

        listed["result"]["tools"].as_array().unwrap().clone()
    }

    async fn names(&self, user: Uuid, scope: &str) -> Vec<String> {
        self.tools(user, scope)
            .await
            .iter()
            .map(|tool| tool["name"].as_str().unwrap().to_owned())
            .collect()
    }

    async fn search(&self, tool: &str) -> Value {
        self.mcp(
            ME,
            "openid connections",
            "tools/call",
            json!({ "name": tool, "arguments": { "query": "lunch" } }),
        )
        .await
    }

    async fn stored(&self) -> i64 {
        sqlx::query_scalar("SELECT count(*) FROM zumi_api.connected_accounts")
            .fetch_one(&self.db)
            .await
            .unwrap()
    }

    fn listings(&self, server: &str) -> usize {
        self.accounts
            .state
            .lock()
            .unwrap()
            .asked
            .iter()
            .filter(|(asked, method, _)| asked == server && method == "tools/list")
            .count()
    }

    fn revoked(&self) -> Vec<String> {
        self.accounts.state.lock().unwrap().revoked.clone()
    }
}

fn said(answer: &Value) -> (&str, bool) {
    (
        answer["result"]["content"][0]["text"].as_str().unwrap(),
        answer["result"]["isError"].as_bool().unwrap_or_default(),
    )
}

async fn an_account_is_connected_and_used(
    api: &Api,
    id: &str,
    provider: &str,
    scope: &str,
    tool: &str,
) {
    let before = api.item(id).await;

    assert_eq!(before["status"], "available");
    assert_eq!(before["provider"]["id"], provider);
    assert_eq!(before["account"], Value::Null);
    assert_eq!(before["tools"], json!(["search"]));
    assert_eq!(before["transport"], "HTTP");

    let (status, connected) = api.connect(ME, id, "me@example.com", scope).await;

    assert_eq!(status, StatusCode::OK, "{connected}");
    assert_eq!(connected["status"], "active");
    assert_eq!(connected["account"], "me@example.com");
    assert_eq!(api.accounts.state.lock().unwrap().redirects, [REDIRECT]);

    let tools = api.tools(ME, "openid connections").await;

    assert_eq!(tools.len(), 1);
    assert_eq!(tools[0]["name"], tool);
    assert_eq!(tools[0]["annotations"]["readOnlyHint"], true);
    assert_eq!(
        tools[0]["_meta"],
        json!({ "com.zumi/marketplace-item": id })
    );
    assert_eq!(
        tools[0]["inputSchema"]["properties"]["query"]["type"],
        "string"
    );

    let found = api.search(tool).await;

    assert!(said(&found).0.ends_with("found lunch"), "{found}");
    assert_eq!(
        found["result"]["structuredContent"],
        json!({ "provider": provider, "data": { "ids": [1] } })
    );
}

async fn the_account_is_disconnected(api: &Api, id: &str, token: &str) {
    let (_, removed) = api.send(ME, Method::DELETE, &format!("/{id}"), None).await;

    assert_eq!(removed["status"], "available");
    assert_eq!(api.stored().await, 0);
    assert_eq!(api.revoked(), [token]);
    assert_eq!(api.names(ME, "openid connections").await, [] as [&str; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_google_account_goes_through_the_whole_flow(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;

    an_account_is_connected_and_used(&api, "mail", "google", "mail", "mail_search").await;

    api.accounts.state.lock().unwrap().end_access();

    assert_eq!(said(&api.search("mail_search").await).0, "mail found lunch");
    assert_eq!(api.accounts.state.lock().unwrap().refreshes, 1);

    the_account_is_disconnected(&api, "mail", "refresh-1").await;
}

#[sqlx::test(migrations = false)]
async fn a_provider_without_scopes_or_refresh_tokens_goes_through_the_same_flow(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;

    an_account_is_connected_and_used(&api, "board", "acme", "", "board_search").await;
    the_account_is_disconnected(&api, "board", "access-1").await;

    api.connect(ME, "board", "me@example.com", "").await;
    api.accounts.state.lock().unwrap().end_access();

    assert_eq!(
        said(&api.search("board_search").await),
        (
            "Zumi can no longer use Board. The user must reconnect it on the Skills & MCP page.",
            true
        )
    );
    assert_eq!(api.item("board").await["status"], "reconnect_needed");

    let (_, again) = api.connect(ME, "board", "me@example.com", "").await;

    assert_eq!(again["status"], "active");
    assert_eq!(
        said(&api.search("board_search").await).0,
        "board found lunch"
    );
}

#[sqlx::test(migrations = false)]
async fn a_token_is_revoked_alone_when_that_does_not_end_the_whole_account(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "board", "ours@example.com", "").await;

    api.connect(SOMEONE_ELSE, "board", "ours@example.com", "")
        .await;

    api.connect(ME, "board", "ours@example.com", "").await;

    assert_eq!(api.revoked(), ["access-1"]);

    api.send(ME, Method::DELETE, "/board", None).await;

    assert_eq!(api.revoked(), ["access-1", "access-3"]);

    let call = json!({ "name": "board_search", "arguments": { "query": "lunch" } });

    let theirs = api
        .mcp(SOMEONE_ELSE, "openid connections", "tools/call", call)
        .await;

    assert_eq!(said(&theirs).0, "board found lunch");
}

#[sqlx::test(migrations = false)]
async fn googles_consent_page_asks_for_the_items_scopes_and_the_connected_ones(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;

    let first = api.consent("mail").await;
    api.connect(ME, "mail", "me@example.com", "mail").await;
    let second = api.consent("day-plan").await;

    assert_eq!(first["scope"], "openid email mail");
    assert_eq!(first["redirect_uri"], REDIRECT);
    assert_eq!(first["client_id"], "google-client");
    assert_eq!(first["response_type"], "code");
    assert_eq!(first["code_challenge"], "challenge");
    assert_eq!(first["code_challenge_method"], "S256");
    assert_eq!(first["state"], "state");
    assert_eq!(first["access_type"], "offline");
    assert_eq!(first["prompt"], "consent");
    assert_eq!(second["scope"], "openid email days mail");
}

#[sqlx::test(migrations = false)]
async fn only_a_loopback_address_may_receive_the_code(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;

    for redirect in [
        "http://127.0.0.1:49152/",
        "http://127.0.0.1:49152/callback",
        "http://127.0.0.1",
        "http://127.0.0.1:0",
        "http://127.0.0.1:+80",
        "http://127.0.0.1:80@evil.test",
        "http://localhost:49152",
        "https://evil.test",
    ] {
        let (status, body) = api
            .send(
                ME,
                Method::POST,
                "/mail/authorization",
                Some(json!({ "redirectUri": redirect, "codeChallenge": "c", "state": "s" })),
            )
            .await;

        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{redirect}");
        assert_eq!(body["code"], "invalid_request");

        let (status, _) = api
            .send(
                ME,
                Method::PUT,
                "/mail",
                Some(json!({ "version": "1.0", "authorization": {
                    "code": "code", "codeVerifier": "v", "redirectUri": redirect,
                } })),
            )
            .await;

        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{redirect}");
    }
}

#[sqlx::test(migrations = false)]
async fn a_connection_that_does_not_cover_the_items_is_refused(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;

    let (status, unticked) = api.connect(ME, "mail", "me@example.com", "").await;

    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(unticked["code"], "access_not_granted");
    assert_eq!(api.stored().await, 0);
    assert_eq!(api.revoked().len(), 1);

    let (status, no_code) = api
        .send(
            ME,
            Method::PUT,
            "/mail",
            Some(json!({ "version": "1.0", "authorization": {
                "code": "used", "codeVerifier": "the-verifier", "redirectUri": REDIRECT,
            } })),
        )
        .await;

    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(no_code["code"], "access_not_granted");

    let (status, without) = api
        .send(ME, Method::PUT, "/mail", Some(json!({ "version": "1.0" })))
        .await;

    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(without["code"], "access_not_granted");

    api.connect(ME, "mail", "me@example.com", "mail").await;
    let (_, lost) = api.connect(ME, "day-plan", "me@example.com", "days").await;

    assert_eq!(lost["code"], "access_not_granted");
    assert_eq!(api.revoked().len(), 1);
    assert_eq!(api.item("mail").await["status"], "active");
    assert_eq!(said(&api.search("mail_search").await).0, "mail found lunch");
}

#[sqlx::test(migrations = false)]
async fn a_providers_items_share_one_account_and_the_last_one_ends_its_access(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    let (status, other) = api
        .connect(ME, "day-plan", "other@example.com", "mail days")
        .await;

    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(other["code"], "other_account");
    assert_eq!(api.revoked(), ["refresh-2"]);
    assert_eq!(api.item("mail").await["account"], "me@example.com");

    let (_, second) = api
        .connect(ME, "day-plan", "me@example.com", "mail days")
        .await;

    assert_eq!(second["status"], "active");
    assert_eq!(
        api.names(ME, "openid connections").await,
        ["mail_search", "day_plan_search"]
    );

    api.send(ME, Method::DELETE, "/mail", None).await;

    assert_eq!(api.revoked().len(), 1);
    assert_eq!(
        said(&api.search("day_plan_search").await).0,
        "days found lunch"
    );

    let gone = api.search("mail_search").await;

    assert_eq!(
        said(&gone),
        (
            "Mail isn't connected. The user can connect it on the Skills & MCP page.",
            true
        )
    );

    api.accounts.state.lock().unwrap().down = true;
    let (status, last) = api.send(ME, Method::DELETE, "/day-plan", None).await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(last["status"], "available");
    assert_eq!(api.stored().await, 0);
}

#[sqlx::test(migrations = false)]
async fn an_account_two_users_connected_is_not_revoked_while_one_still_uses_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "ours@example.com", "mail").await;

    api.connect(SOMEONE_ELSE, "mail", "ours@example.com", "mail")
        .await;

    api.send(ME, Method::DELETE, "/mail", None).await;

    assert_eq!(api.revoked(), [] as [&str; 0]);

    api.send(SOMEONE_ELSE, Method::DELETE, "/mail", None).await;

    assert_eq!(api.revoked(), ["refresh-2"]);
}

#[sqlx::test(migrations = false)]
async fn a_provider_that_ended_the_access_makes_the_item_ask_for_a_reconnect(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;
    api.names(ME, "openid connections").await;
    api.accounts.state.lock().unwrap().end_consent();

    assert_eq!(said(&api.search("mail_search").await), (RECONNECT, true));

    let item = api.item("mail").await;

    assert_eq!(item["status"], "reconnect_needed");
    assert_eq!(item["account"], "me@example.com");
    assert_eq!(said(&api.search("mail_search").await), (RECONNECT, true));
    assert_eq!(api.accounts.state.lock().unwrap().refreshes, 1);

    let (_, again) = api.connect(ME, "mail", "new@example.com", "mail").await;

    assert_eq!(again["status"], "active");
    assert_eq!(again["account"], "new@example.com");
    assert_eq!(said(&api.search("mail_search").await).0, "mail found lunch");
}

#[sqlx::test(migrations = false)]
async fn an_expired_token_is_refreshed_once_for_calls_at_the_same_time(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.accounts.state.lock().unwrap().expires_in = 30;
    api.connect(ME, "mail", "me@example.com", "mail").await;
    api.accounts.state.lock().unwrap().expires_in = 3600;

    let (one, two) = tokio::join!(api.search("mail_search"), api.search("mail_search"));

    assert_eq!(said(&one).0, "mail found lunch");
    assert_eq!(said(&two).0, "mail found lunch");
    assert_eq!(api.accounts.state.lock().unwrap().refreshes, 1);
}

#[sqlx::test(migrations = false)]
async fn only_a_run_with_the_scope_of_the_user_who_connected_gets_the_tools(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    assert_eq!(api.names(ME, "openid search").await, ["web_search"]);
    assert_eq!(
        api.names(SOMEONE_ELSE, "openid connections").await,
        [] as [&str; 0]
    );

    let call = json!({ "name": "mail_search", "arguments": { "query": "lunch" } });

    let refused = api
        .mcp(ME, "openid search", "tools/call", call.clone())
        .await;

    assert_eq!(
        refused["error"]["message"],
        "This run may not use the tool."
    );

    let theirs = api
        .mcp(SOMEONE_ELSE, "openid connections", "tools/call", call)
        .await;

    assert!(said(&theirs).1);

    let written = api
        .mcp(
            ME,
            "openid connections",
            "tools/call",
            json!({ "name": "mail_send", "arguments": {} }),
        )
        .await;

    assert_eq!(
        written["error"]["message"],
        "This run may not use the tool."
    );
    assert_eq!(api.accounts.state.lock().unwrap().calls("tools/call"), 0);
}

#[sqlx::test(migrations = false)]
async fn tools_are_listed_from_the_servers_once_and_a_slow_server_takes_away_only_its_own(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;
    api.connect(ME, "slow", "me@example.com", "mail slow").await;

    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);
    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);

    assert_eq!(api.listings("mail"), 1);
    assert_eq!(api.listings("slow"), 1);
    assert!(
        api.accounts
            .state
            .lock()
            .unwrap()
            .asked
            .iter()
            .all(|(_, _, token)| token.starts_with("access-"))
    );
}

#[sqlx::test(migrations = false)]
async fn an_answer_is_cut_and_never_stored(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    let long = api
        .mcp(
            ME,
            "openid connections",
            "tools/call",
            json!({ "name": "mail_search", "arguments": { "query": "é".repeat(100) } }),
        )
        .await;

    assert_eq!(
        said(&long).0,
        format!(
            "mail found {}\n[The rest was left out because it is too long.]",
            "é".repeat(29)
        )
    );

    let kept: i64 = sqlx::query_scalar("SELECT count(*) FROM zumi_api.tool_idempotency_keys")
        .fetch_one(&api.db)
        .await
        .unwrap();

    assert_eq!(kept, 0);
}

#[sqlx::test(migrations = false)]
async fn tokens_are_encrypted_for_their_user_and_provider(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    api.connect(SOMEONE_ELSE, "mail", "them@example.com", "mail")
        .await;

    let tokens: Vec<u8> =
        sqlx::query_scalar("SELECT tokens FROM zumi_api.connected_accounts WHERE user_id = $1")
            .bind(ME)
            .fetch_one(&api.db)
            .await
            .unwrap();

    assert!(!String::from_utf8_lossy(&tokens).contains("access-"));

    sqlx::query(
        "UPDATE zumi_api.connected_accounts mine SET tokens = theirs.tokens, nonce = theirs.nonce \
         FROM zumi_api.connected_accounts theirs WHERE mine.user_id = $1 AND theirs.user_id = $2",
    )
    .bind(ME)
    .bind(SOMEONE_ELSE)
    .execute(&api.db)
    .await
    .unwrap();

    assert_eq!(said(&api.search("mail_search").await), (RECONNECT, true));
}

#[sqlx::test(migrations = false)]
async fn an_update_that_needs_more_access_is_installed_and_asks_for_a_reconnect(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let mut api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    let url = format!("{}/mcp/mail", api.accounts.url);

    api.catalog(&[server("mail", "1.1", &url, "google", "mail, labels")
        .replace("tools: [search]", "tools: [search, send]")]);

    api.restart().await;

    assert_eq!(api.item("mail").await["status"], "update_available");
    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);
    assert_eq!(said(&api.search("mail_search").await).0, "mail found lunch");

    let (status, updated) = api
        .send(ME, Method::PUT, "/mail", Some(json!({ "version": "1.1" })))
        .await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(updated["status"], "reconnect_needed");
    assert_eq!(said(&api.search("mail_search").await), (RECONNECT, true));
}

#[sqlx::test(migrations = false)]
async fn a_provider_without_a_client_is_not_set_up(_: PgPoolOptions, options: PgConnectOptions) {
    let mut api = Api::start(options).await;
    api.google_client = "";
    api.restart().await;

    assert_eq!(api.item("mail").await["status"], "not_set_up");
    assert_eq!(api.item("board").await["status"], "available");

    let (status, refused) = api.connect(ME, "mail", "me@example.com", "mail").await;

    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(refused["code"], "not_set_up");

    let (status, refused) = api
        .send(
            ME,
            Method::POST,
            "/mail/authorization",
            Some(json!({ "redirectUri": REDIRECT, "codeChallenge": "c", "state": "s" })),
        )
        .await;

    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(refused["code"], "not_set_up");
}

#[sqlx::test(migrations = false)]
async fn a_provider_that_is_down_is_said_so(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    {
        let mut state = api.accounts.state.lock().unwrap();
        state.down = true;
        state.end_access();
    }

    let (status, failed) = api.connect(ME, "mail", "me@example.com", "mail").await;

    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert_eq!(failed["code"], "provider_unavailable");
    assert_eq!(
        said(&api.search("mail_search").await),
        ("Mail didn't answer. Try again later.", true)
    );
    assert_eq!(api.item("mail").await["status"], "active");
}

#[sqlx::test(migrations = false)]
async fn a_failed_listing_is_not_repeated_at_once_and_keeps_the_tools_known_before(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let mut api = Api::start(options).await;
    api.tools_max_age = Duration::ZERO;
    api.restart().await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);

    api.accounts.state.lock().unwrap().refusal =
        Some(("tools/list", StatusCode::INTERNAL_SERVER_ERROR, "down"));

    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);
    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);
    assert_eq!(said(&api.search("mail_search").await).0, "mail found lunch");

    assert_eq!(api.listings("mail"), 2);
}

#[sqlx::test(migrations = false)]
async fn calls_that_wait_for_a_refresh_leave_the_database_free(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Arc::new(Api::start(options).await);
    api.connect(ME, "mail", "me@example.com", "mail").await;
    api.names(ME, "openid connections").await;

    {
        let mut state = api.accounts.state.lock().unwrap();
        state.end_access();
        state.refresh_delay = Duration::from_millis(600);
    }

    let calls: Vec<_> = (0..20)
        .map(|_| {
            let api = Arc::clone(&api);
            tokio::spawn(async move { said(&api.search("mail_search").await).0.to_owned() })
        })
        .collect();

    tokio::time::sleep(Duration::from_millis(200)).await;
    let listed = tokio::time::timeout(Duration::from_millis(250), api.item("mail")).await;

    assert_eq!(listed.unwrap()["status"], "active");

    for call in calls {
        assert_eq!(call.await.unwrap(), "mail found lunch");
    }

    assert_eq!(api.accounts.state.lock().unwrap().refreshes, 1);
}

#[sqlx::test(migrations = false)]
async fn a_refresh_the_call_did_not_wait_for_is_still_stored(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;
    api.names(ME, "openid connections").await;

    {
        let mut state = api.accounts.state.lock().unwrap();
        state.end_access();
        state.rotates = true;
        state.call_delay = Duration::from_millis(600);
        state.refresh_delay = Duration::from_millis(600);
    }

    assert_eq!(
        said(&api.search("mail_search").await),
        ("Mail didn't answer. Try again later.", true)
    );

    tokio::time::sleep(Duration::from_millis(500)).await;
    api.accounts.state.lock().unwrap().call_delay = Duration::ZERO;

    assert_eq!(said(&api.search("mail_search").await).0, "mail found lunch");
    assert_eq!(api.accounts.state.lock().unwrap().refreshes, 1);
}

#[derive(Clone, Default)]
struct Logs(Arc<Mutex<Vec<u8>>>);

impl io::Write for Logs {
    fn write(&mut self, line: &[u8]) -> io::Result<usize> {
        self.0.lock().unwrap().write(line)
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[sqlx::test(migrations = false)]
async fn a_refused_request_is_said_so_and_its_body_is_not_logged(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.connect(ME, "mail", "me@example.com", "mail").await;
    api.names(ME, "openid connections").await;
    let logs = Logs::default();
    let written = logs.clone();

    let _guard = tracing_subscriber::registry()
        .with(telemetry::filter("info", zumi_api::DISABLED_LOG_TARGETS).unwrap())
        .with(tracing_subscriber::fmt::layer().with_writer(move || written.clone()))
        .set_default();

    let _other = tracing::Dispatch::new(tracing_subscriber::registry());

    for (method, status) in [
        ("tools/call", StatusCode::FORBIDDEN),
        ("tools/call", StatusCode::TOO_MANY_REQUESTS),
        ("initialize", StatusCode::BAD_REQUEST),
    ] {
        api.accounts.state.lock().unwrap().refusal =
            Some((method, status, "the secret of the mail"));

        assert_eq!(
            said(&api.search("mail_search").await),
            ("Mail refused the request.", true),
            "{method} {status}"
        );
    }

    let logs = String::from_utf8(logs.0.lock().unwrap().clone()).unwrap();

    assert!(logs.contains("an MCP server's tool failed"), "{logs}");
    assert!(!logs.contains("the secret of the mail"), "{logs}");
    assert_eq!(api.accounts.state.lock().unwrap().refreshes, 0);
}

#[sqlx::test(migrations = false)]
async fn a_grant_that_cannot_be_stored_is_revoked(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;

    sqlx::query(
        "ALTER TABLE zumi_api.marketplace_installs ADD CONSTRAINT refused CHECK (false) NOT VALID",
    )
    .execute(&api.db)
    .await
    .unwrap();

    let (status, _) = api.connect(ME, "mail", "me@example.com", "mail").await;

    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(api.stored().await, 0);
    assert_eq!(api.revoked(), ["refresh-1"]);
}

#[sqlx::test(migrations = false)]
async fn an_approved_tool_its_server_says_writes_is_neither_offered_nor_called(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let mut api = Api::start(options).await;
    let url = format!("{}/mcp/mail", api.accounts.url);

    api.catalog(&[server("mail", "1.0", &url, "google", "mail")
        .replace("tools: [search]", "tools: [search, purge]")]);

    api.restart().await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    let called = api.search("mail_purge").await;

    assert_eq!(
        said(&called),
        (
            "Zumi may not use this tool, since it can change things.",
            true
        )
    );
    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);
    assert_eq!(api.accounts.state.lock().unwrap().calls("tools/call"), 0);
}

impl Api {
    async fn start_with_writes(options: PgConnectOptions) -> Self {
        let mut api = Self::start(options).await;
        let url = format!("{}/mcp/modern", api.accounts.url);

        api.catalog(&[server("mail", "1.0", &url, "google", "mail").replace(
            "tools: [search]",
            "tools: [search]\n    writes: [{ name: post, arguments: [to] }]",
        )]);

        api.restart().await;
        api.connect(ME, "mail", "me@example.com", "mail").await;

        api
    }

    async fn call(&self, tool: &str, call: &str, arguments: Value, answer: Option<Value>) -> Value {
        let mut params = json!({
            "name": tool,
            "arguments": arguments,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": { "elicitation": { "form": {} } },
            },
        });

        if let Some(Value::Object(answer)) = answer {
            params.as_object_mut().unwrap().extend(answer);
        }

        reqwest::Client::new()
            .post(format!("http://{}/api/mcp", self.address))
            .header("accept", "application/json, text/event-stream")
            .header("mcp-protocol-version", "2026-07-28")
            .header("mcp-method", "tools/call")
            .header("mcp-name", tool)
            .header(RUN_ID, MY_RUN.to_string())
            .header(TOOL_CALL_ID, call)
            .bearer_auth(self.keycloak.run_token(ME, "openid connections"))
            .json(&json!({ "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap()
    }

    async fn post(&self, call: &str, arguments: Value, answer: Option<Value>) -> Value {
        self.call("mail_post", call, arguments, answer).await
    }

    async fn kept(&self) -> i64 {
        sqlx::query_scalar("SELECT count(*) FROM zumi_api.tool_idempotency_keys")
            .fetch_one(&self.db)
            .await
            .unwrap()
    }

    fn posted(&self) -> Vec<Value> {
        self.accounts.state.lock().unwrap().posted.clone()
    }
}

#[sqlx::test(migrations = false)]
async fn a_tool_the_catalog_lists_as_writing_is_offered_as_one_with_only_the_arguments_it_names(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;

    let tools = api.tools(ME, "openid connections").await;
    let left_out = api.post("one", json!({ "draftId": "r1" }), None).await;
    let unknown = api.post("two", json!({ "draft_id": "r1" }), None).await;

    assert_eq!(api.item("mail").await["tools"], json!(["search", "post"]));

    let post = tools
        .iter()
        .find(|tool| tool["name"] == "mail_post")
        .unwrap();

    assert_eq!(post["annotations"]["readOnlyHint"], false);
    assert_eq!(
        post["inputSchema"]["properties"],
        json!({ "to": { "type": "string" } })
    );
    assert_eq!(
        said(&left_out),
        ("Zumi can't use draftId here. Leave it out.", true)
    );
    assert_eq!(
        said(&unknown),
        ("Zumi can't use draft_id here. Leave it out.", true)
    );
    assert_eq!(api.posted(), [] as [Value; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_renamed_write_sends_its_markdown_formatted(_: PgPoolOptions, options: PgConnectOptions) {
    let mut api = Api::start(options).await;
    let url = format!("{}/mcp/modern", api.accounts.url);

    api.catalog(&[server("mail", "1.0", &url, "google", "mail").replace(
        "tools: [search]",
        "tools: [search]\n    writes: [{ name: note, tool: post, description: Posts a note., \
         arguments: [to, text], markdown: text }]",
    )]);

    api.restart().await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    let tools = api.tools(ME, "openid connections").await;

    api.call(
        "mail_note",
        "one",
        json!({ "to": "ana@example.com", "text": "Hi **Ana**" }),
        None,
    )
    .await;

    let raw = api
        .call("mail_note", "two", json!({ "htmlBody": "<b>Hi</b>" }), None)
        .await;

    let note = tools
        .iter()
        .find(|tool| tool["name"] == "mail_note")
        .unwrap();

    assert_eq!(note["description"], "Posts a note.");
    assert_eq!(
        note["inputSchema"]["properties"]["text"]["description"],
        "The message, in Markdown."
    );
    assert_eq!(
        said(&raw),
        ("Zumi can't use htmlBody here. Leave it out.", true)
    );

    let posted = api.posted();

    assert_eq!(posted.len(), 1);
    assert_eq!(
        posted[0],
        json!({ "to": "ana@example.com", "htmlBody": "<p>Hi <strong>Ana</strong></p>\n" })
    );
}

#[sqlx::test(migrations = false)]
async fn a_repeated_write_answers_the_same_and_runs_once(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });

    let first = api.post("one", email.clone(), None).await;
    let repeated = api.post("one", email.clone(), None).await;
    api.post("two", email.clone(), None).await;

    assert_eq!(said(&first), ("Posted 1", false));
    assert_eq!(first["result"], repeated["result"]);
    assert_eq!(api.posted(), [email.clone(), email]);
}

#[sqlx::test(migrations = false)]
async fn a_call_id_used_for_another_call_is_refused_and_not_sent(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });
    let first = api.post("one", email.clone(), None).await;

    for (tool, arguments) in [
        ("mail_post", json!({ "to": "ben@example.com" })),
        ("mail_search", email.clone()),
    ] {
        let refused = api.call(tool, "one", arguments, None).await;

        assert_eq!(
            said(&refused),
            (
                "This wasn't done, because its tool call id was already used for another call. \
                 Call the tool again.",
                true
            ),
            "{tool}"
        );
    }

    let repeated = api.post("one", email.clone(), None).await;

    assert_eq!(first["result"], repeated["result"]);
    assert_eq!(api.posted(), [email]);
}

#[sqlx::test(migrations = false)]
async fn a_write_that_may_have_run_is_not_run_again(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });

    let unknown = "Mail didn't answer, so this may or may not have been done. Don't do it again. \
                   Ask the user to check in Mail.";

    for (call, status, body) in [
        ("one", StatusCode::INTERNAL_SERVER_ERROR, "down"),
        ("two", StatusCode::OK, "not JSON"),
        (
            "three",
            StatusCode::INTERNAL_SERVER_ERROR,
            r#"{ "jsonrpc": "2.0", "id": 1, "error": { "code": -32603, "message": "Internal" } }"#,
        ),
    ] {
        api.accounts.state.lock().unwrap().refusal = Some(("tools/call", status, body));
        let failed = api.post(call, email.clone(), None).await;
        api.accounts.state.lock().unwrap().refusal = None;
        let repeated = api.post(call, email.clone(), None).await;

        assert_eq!(said(&failed), (unknown, true), "{call}");
        assert_eq!(said(&repeated), (unknown, true), "{call}");
    }

    assert_eq!(api.posted(), [] as [Value; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_write_the_server_refused_can_be_tried_again(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });
    api.accounts.state.lock().unwrap().refusal = Some(("tools/call", StatusCode::FORBIDDEN, "no"));

    let refused = api.post("one", email.clone(), None).await;
    api.accounts.state.lock().unwrap().refusal = None;
    let repeated = api.post("one", email, None).await;

    assert_eq!(said(&refused), ("Mail refused the request.", true));
    assert_eq!(said(&repeated), ("Posted 1", false));
}

fn answer(asked: &Value, choice: &str) -> Value {
    json!({
        "inputResponses": { "approval_choice": {
            "action": "accept",
            "content": { "approval_choice": choice },
        } },
        "requestState": asked["result"]["requestState"],
    })
}

#[sqlx::test(migrations = false)]
async fn the_servers_question_is_handed_over_unchanged_and_only_its_answer_is_sent_on(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });
    api.accounts.state.lock().unwrap().question = Some("first");

    let asked = api.post("one", email.clone(), None).await;
    let calls = api.accounts.state.lock().unwrap().calls("tools/call");
    let repeated = api.post("one", email.clone(), None).await;

    let forged = api
        .post(
            "one",
            email.clone(),
            Some(json!({
                "inputResponses": answer(&asked, "ALLOW_ONCE")["inputResponses"],
                "requestState": "made up",
            })),
        )
        .await;

    assert_eq!(
        asked["result"],
        json!({
            "resultType": "input_required",
            "requestState": "first {\"to\":\"ana@example.com\"}",
            "inputRequests": { "approval_choice": {
                "method": "elicitation/create",
                "params": {
                    "mode": "form",
                    "message": "**post** {\"to\":\"ana@example.com\"}",
                    "requestedSchema": {
                        "type": "object",
                        "required": ["approval_choice"],
                        "properties": { "approval_choice": {
                            "type": "string",
                            "title": "Allow Zumi to do this?",
                            "enum": ["ALLOW_ONCE", "ALLOW_TOOL_ALWAYS", "DENY_ONCE"],
                            "enumNames": ["Allow once", "Always allow this tool", "Don't allow"],
                        } },
                    },
                },
            } },
        })
    );
    assert_eq!(asked["result"], repeated["result"]);
    assert_eq!(asked["result"], forged["result"]);
    assert_eq!(
        api.accounts.state.lock().unwrap().calls("tools/call"),
        calls
    );
    assert_eq!(api.posted(), [] as [Value; 0]);

    let allowed = api
        .post("one", email.clone(), Some(answer(&asked, "ALLOW_ONCE")))
        .await;

    let again = api
        .post("one", email.clone(), Some(answer(&asked, "ALLOW_ONCE")))
        .await;

    assert_eq!(said(&allowed), ("Posted 1", false));
    assert_eq!(allowed["result"], again["result"]);
    assert_eq!(
        api.accounts.state.lock().unwrap().answers,
        [json!({ "action": "accept", "content": { "approval_choice": "ALLOW_ONCE" } })]
    );
    assert_eq!(api.posted(), [email]);
}

#[sqlx::test(migrations = false)]
async fn a_no_to_the_servers_question_stands_when_it_no_longer_asks(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });
    api.accounts.state.lock().unwrap().question = Some("first");
    let asked = api.post("one", email.clone(), None).await;

    let denied = api
        .post("one", email.clone(), Some(answer(&asked, "DENY_ONCE")))
        .await;

    api.accounts.state.lock().unwrap().question = None;
    let repeated = api.post("one", email, None).await;

    assert_eq!(said(&denied), ("Action canceled.", true));
    assert_eq!(denied["result"], repeated["result"]);
    assert_eq!(api.posted(), [] as [Value; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_second_question_is_handed_over_and_takes_only_its_own_answer(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });
    api.accounts.state.lock().unwrap().question = Some("first");
    let first = api.post("one", email.clone(), None).await;
    api.accounts.state.lock().unwrap().question = Some("second");

    let second = api
        .post("one", email.clone(), Some(answer(&first, "ALLOW_ONCE")))
        .await;

    let calls = api.accounts.state.lock().unwrap().calls("tools/call");

    let repeated = api
        .post("one", email.clone(), Some(answer(&first, "ALLOW_ONCE")))
        .await;

    assert_eq!(
        second["result"]["requestState"],
        "second {\"to\":\"ana@example.com\"}"
    );
    assert_eq!(second["result"], repeated["result"]);
    assert_eq!(
        api.accounts.state.lock().unwrap().calls("tools/call"),
        calls
    );
    assert_eq!(api.posted(), [] as [Value; 0]);

    let allowed = api
        .post("one", email.clone(), Some(answer(&second, "ALLOW_ONCE")))
        .await;

    assert_eq!(said(&allowed), ("Posted 1", false));
    assert_eq!(api.posted(), [email]);
}

#[sqlx::test(migrations = false)]
async fn an_answer_to_a_question_no_row_holds_is_not_sent_with_a_new_write(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let email = json!({ "to": "ana@example.com" });
    api.accounts.state.lock().unwrap().question = Some("first");
    let asked = api.post("one", email.clone(), None).await;

    let other = api
        .post("two", email, Some(answer(&asked, "ALLOW_ONCE")))
        .await;

    assert_eq!(other["result"]["resultType"], "input_required");
    assert_eq!(api.accounts.state.lock().unwrap().answers, [] as [Value; 0]);
    assert_eq!(api.posted(), [] as [Value; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_reads_question_is_handed_over_and_its_answer_sent_on_without_keeping_either(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    let query = json!({ "query": "lunch" });
    api.accounts.state.lock().unwrap().question = Some("first");

    let asked = api.call("mail_search", "one", query.clone(), None).await;
    let kept = api.kept().await;

    let found = api
        .call(
            "mail_search",
            "one",
            query,
            Some(answer(&asked, "ALLOW_ONCE")),
        )
        .await;

    assert_eq!(asked["result"]["resultType"], "input_required");
    assert_eq!(kept, 0);
    assert_eq!(said(&found), ("modern found lunch", false));
    assert_eq!(
        api.accounts.state.lock().unwrap().answers,
        [json!({ "action": "accept", "content": { "approval_choice": "ALLOW_ONCE" } })]
    );
    assert_eq!(api.kept().await, 0);
}

#[sqlx::test(migrations = false)]
async fn an_older_client_is_refused_the_servers_question(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start_with_writes(options).await;
    api.accounts.state.lock().unwrap().question = Some("first");

    let refused = api
        .mcp(
            ME,
            "openid connections",
            "tools/call",
            json!({ "name": "mail_search", "arguments": { "query": "lunch" } }),
        )
        .await;

    assert_eq!(
        refused["error"],
        json!({
            "code": -32600,
            "message": "InputRequiredResult requires negotiated protocol version 2026-07-28 or newer",
        })
    );
}

#[sqlx::test(migrations = false)]
async fn every_run_gets_the_memory_tools_of_its_own_users_bank(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let mut api = Api::start(options).await;
    api.memory = true;
    api.restart().await;
    api.accounts.state.lock().unwrap().allow(HINDSIGHT_KEY);

    assert_eq!(
        api.names(ME, "openid connections").await,
        [
            "hindsight_search",
            "hindsight_send",
            "hindsight_post",
            "hindsight_purge"
        ]
    );
    assert_eq!(api.names(ME, "openid search").await, ["web_search"]);

    let recalled = api.search("hindsight_search").await;
    let again = api.search("hindsight_search").await;

    let theirs = api
        .mcp(
            SOMEONE_ELSE,
            "openid connections",
            "tools/call",
            json!({ "name": "hindsight_search", "arguments": { "query": "lunch" } }),
        )
        .await;

    assert_eq!(
        said(&recalled),
        (format!("{ME} found lunch").as_str(), false)
    );
    assert_eq!(
        said(&theirs),
        (format!("{SOMEONE_ELSE} found lunch").as_str(), false)
    );
    assert!(
        api.accounts
            .state
            .lock()
            .unwrap()
            .asked
            .iter()
            .all(
                |(bank, _, token)| [ME.to_string(), SOMEONE_ELSE.to_string()].contains(bank)
                    && token == HINDSIGHT_KEY
            )
    );
    assert_eq!(said(&again), said(&recalled));
    assert_eq!(api.stored().await, 0);

    let mission = include_str!("../../src/mcp/connected/retain_mission.md");

    assert_eq!(
        api.accounts.state.lock().unwrap().banks,
        [
            (ME.to_string(), json!({ "retain_mission": mission })),
            (
                SOMEONE_ELSE.to_string(),
                json!({ "retain_mission": mission })
            ),
        ]
    );
}

#[sqlx::test(migrations = false)]
async fn memory_that_refuses_the_key_takes_away_only_its_own_tools(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let mut api = Api::start(options).await;
    api.memory = true;
    api.restart().await;
    api.connect(ME, "mail", "me@example.com", "mail").await;

    assert_eq!(api.names(ME, "openid connections").await, ["mail_search"]);

    let failed = api.search("hindsight_search").await;

    assert_eq!(
        said(&failed),
        ("Memory didn't answer. Try again later.", true)
    );
}
