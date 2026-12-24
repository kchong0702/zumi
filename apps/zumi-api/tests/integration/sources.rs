use std::{sync::Arc, time::Duration};

use reqwest::{
    Client, RequestBuilder, StatusCode,
    header::{CONTENT_TYPE, LOCATION},
    redirect::Policy,
};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use uuid::Uuid;
use zumi_api::{config::Sources, schema::Schema};

use crate::common::{self, FakeBucket, FakeKeycloak};

pub const ME: Uuid = Uuid::from_u128(1);
pub const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
pub const MY_RUN: Uuid = Uuid::from_u128(21);
pub const THEIR_RUN: Uuid = Uuid::from_u128(22);
pub const ENDED_RUN: Uuid = Uuid::from_u128(23);
const PAGE: &str = "<p>Pods run containers.</p>";
const PAGE_HASH: &str = "f51dccf858a36af391a44bbdcc92d16f85a7ba6814c725d3cb484c29ef44890f";

pub struct Api {
    pub keycloak: Arc<FakeKeycloak>,
    pub bucket: Arc<FakeBucket>,
    pub address: String,
    pub client: Client,
}

impl Api {
    pub async fn start(options: PgConnectOptions, edit: impl FnOnce(&mut Sources)) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let bucket = FakeBucket::start().await;
        let schema = Schema::connect(options.clone(), "zumi_api", Duration::from_secs(5));
        schema.migrate().await.unwrap();

        let mut config = common::config(
            &keycloak,
            "http://127.0.0.1:9",
            common::search("http://127.0.0.1:9"),
        );

        config.sources.url = bucket.url.parse().unwrap();
        edit(&mut config.sources);
        let router = common::router(config, schema.pool()).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        sqlx::query(
            "INSERT INTO zumi_api.runs (id, user_id, scope, ended_at) VALUES \
             ($1, $4, '', NULL), \
             ($2, $5, '', NULL), \
             ($3, $4, '', now())",
        )
        .bind(MY_RUN)
        .bind(THEIR_RUN)
        .bind(ENDED_RUN)
        .bind(ME)
        .bind(SOMEONE_ELSE)
        .execute(&PgPoolOptions::new().connect_with(options).await.unwrap())
        .await
        .unwrap();

        Self {
            keycloak,
            bucket,
            address,
            client: Client::builder().redirect(Policy::none()).build().unwrap(),
        }
    }

    pub fn keep(&self, caller: &str, hash: &str, run: Uuid, user: Uuid) -> RequestBuilder {
        self.client
            .put(format!("http://{}/api/sources/{hash}", self.address))
            .bearer_auth(caller)
            .header("Run-Id", run.to_string())
            .header("User-Id", user.to_string())
            .header("Source-Origin", "web")
            .header(CONTENT_TYPE, "text/html")
            .body(PAGE)
    }

    fn open(&self, path: &str, user: Uuid) -> RequestBuilder {
        self.client
            .get(format!("http://{}{path}", self.address))
            .bearer_auth(self.keycloak.app_token(user, |_| {}))
    }
}

pub async fn answer(request: RequestBuilder) -> (StatusCode, Value) {
    let response = request.send().await.unwrap();

    (response.status(), response.json().await.unwrap())
}

#[sqlx::test(migrations = false)]
async fn sends_only_a_files_own_user_to_a_short_link_to_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |_| {}).await;
    let harness = api.keycloak.client_token("zumi-harness");

    let (status, kept) = answer(api.keep(&harness, PAGE_HASH, MY_RUN, ME)).await;

    assert_eq!(status, StatusCode::OK, "{kept}");
    assert_eq!(kept, json!({ "url": format!("/api/sources/{PAGE_HASH}") }));

    let path = kept["url"].as_str().unwrap();
    let sent = api.open(path, ME).send().await.unwrap();

    assert_eq!(sent.status(), StatusCode::TEMPORARY_REDIRECT);

    let opened = api
        .client
        .get(sent.headers()[LOCATION].to_str().unwrap())
        .send()
        .await
        .unwrap();

    assert_eq!(opened.headers()[CONTENT_TYPE], "text/html");
    assert_eq!(opened.text().await.unwrap(), PAGE);

    let (status, refused) = answer(api.open(path, SOMEONE_ELSE)).await;

    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(refused["code"], "not_found");

    let (status, _) = answer(api.keep(&harness, PAGE_HASH, THEIR_RUN, SOMEONE_ELSE)).await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(api.bucket.objects(), 2);
}

#[sqlx::test(migrations = false)]
async fn keeps_only_the_named_file_for_a_run_that_is_the_users_and_goes_on(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |_| {}).await;
    let harness = api.keycloak.client_token("zumi-harness");
    let other_hash = "0".repeat(64);

    for (case, request, expected, code) in [
        (
            "the user's own app",
            api.keep(&api.keycloak.app_token(ME, |_| {}), PAGE_HASH, MY_RUN, ME),
            StatusCode::FORBIDDEN,
            "forbidden",
        ),
        (
            "another user's run",
            api.keep(&harness, PAGE_HASH, THEIR_RUN, ME),
            StatusCode::NOT_FOUND,
            "not_found",
        ),
        (
            "an ended run",
            api.keep(&harness, PAGE_HASH, ENDED_RUN, ME),
            StatusCode::CONFLICT,
            "run_ended",
        ),
        (
            "bytes that don't match the hash",
            api.keep(&harness, &other_hash, MY_RUN, ME),
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
        ),
        (
            "a file over the limit",
            api.keep(&harness, PAGE_HASH, MY_RUN, ME)
                .body("x".repeat(65)),
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
        ),
    ] {
        let (status, body) = answer(request).await;

        assert_eq!(status, expected, "{case}");
        assert_eq!(body["code"], code, "{case}");
    }

    assert_eq!(api.bucket.objects(), 0);
}

#[sqlx::test(migrations = false)]
async fn finds_no_file_for_an_unknown_or_malformed_hash(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |_| {}).await;
    let harness = api.keycloak.client_token("zumi-harness");
    answer(api.keep(&harness, PAGE_HASH, THEIR_RUN, SOMEONE_ELSE)).await;

    for hash in [
        "0".repeat(64),
        "short".into(),
        format!("..%2F{SOMEONE_ELSE}%2F{PAGE_HASH}"),
    ] {
        let (status, body) = answer(api.open(&format!("/api/sources/{hash}"), ME)).await;

        assert_eq!(status, StatusCode::NOT_FOUND, "{hash}");
        assert_eq!(body["code"], "not_found", "{hash}");
    }
}

#[sqlx::test(migrations = false)]
async fn answers_sources_unavailable_when_the_bucket_is_down(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |sources| {
        sources.url = "http://127.0.0.1:9".parse().unwrap();
    })
    .await;

    let harness = api.keycloak.client_token("zumi-harness");

    for request in [
        api.keep(&harness, PAGE_HASH, MY_RUN, ME),
        api.open(&format!("/api/sources/{PAGE_HASH}"), ME),
    ] {
        let (status, body) = answer(request).await;

        assert_eq!(status, StatusCode::BAD_GATEWAY);
        assert_eq!(body["code"], "sources_unavailable");
    }
}
