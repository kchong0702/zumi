use std::{collections::HashMap, fs, sync::Arc, time::Duration};

use reqwest::{Method, StatusCode, Url};
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tempfile::TempDir;
use uuid::Uuid;
use zumi_api::{RUN_ID, TOOL_CALL_ID, background::Background, schema::Schema};

use crate::common::{self, Acme, FakeAccounts, FakeKeycloak};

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
    schema: Schema,
    db: PgPool,
    google_client: &'static str,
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
        let google = &mut config.connections.google;
        google.client_id = self.google_client.into();
        google.client_secret = "google-secret".into();
        google.token_url = format!("{}/token", self.accounts.url).parse().unwrap();
        google.revoke_url = format!("{}/revoke", self.accounts.url).parse().unwrap();
        let mut providers = zumi_api::providers(&config.connections).unwrap();
        providers.push(Arc::new(Acme(Arc::clone(&self.accounts))));

        let router = zumi_api::server::build(
            config,
            self.schema.pool(),
            providers,
            &Background::default(),
        )
        .unwrap();

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        self.address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
    }

    async fn start(options: PgConnectOptions) -> Self {
        let schema = Schema::connect(options.clone(), "zumi_api", Duration::from_secs(5));
        schema.migrate().await.unwrap();
        let db = PgPoolOptions::new().connect_with(options).await.unwrap();

        sqlx::query(
            "INSERT INTO zumi_api.runs (id, user_id, scope) \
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
            schema,
            db,
            google_client: "google-client",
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
            server(
                "board",
                "1.0",
                &format!("{url}/mcp/board"),
                "acme",
                "boards",
            ),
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

async fn an_account_is_connected_used_refreshed_and_disconnected(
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
        tools[0]["inputSchema"]["properties"]["query"]["type"],
        "string"
    );

    let found = api.search(tool).await;

    assert!(said(&found).0.ends_with("found lunch"), "{found}");
    assert_eq!(
        found["result"]["structuredContent"],
        json!({ "provider": provider })
    );

    api.accounts.state.lock().unwrap().end_access();

    assert!(said(&api.search(tool).await).0.ends_with("found lunch"));
    assert_eq!(api.accounts.state.lock().unwrap().refreshes, 1);

    let (_, removed) = api.send(ME, Method::DELETE, &format!("/{id}"), None).await;

    assert_eq!(removed["status"], "available");
    assert_eq!(api.stored().await, 0);
    assert_eq!(api.revoked().len(), 1);
    assert_eq!(api.names(ME, "openid connections").await, [] as [&str; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_google_account_goes_through_the_whole_flow(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;

    an_account_is_connected_used_refreshed_and_disconnected(
        &api,
        "mail",
        "google",
        "mail",
        "mail_search",
    )
    .await;
}

#[sqlx::test(migrations = false)]
async fn another_providers_account_goes_through_the_same_flow(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;

    an_account_is_connected_used_refreshed_and_disconnected(
        &api,
        "board",
        "acme",
        "boards",
        "board_search",
    )
    .await;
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

    let state = api.accounts.state.lock().unwrap();

    let listings = state
        .asked
        .iter()
        .filter(|(server, method, _)| server == "mail" && method == "tools/list")
        .count();

    assert_eq!(listings, 1);
    assert!(
        state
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

    let kept: i64 = sqlx::query_scalar("SELECT count(*) FROM zumi_api.tool_results")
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
