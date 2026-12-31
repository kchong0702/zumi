use std::{env, sync::Arc, time::Duration};

use async_nats::{
    HeaderMap,
    header::NATS_MESSAGE_ID,
    jetstream::{
        self, Context,
        stream::{Config as StreamConfig, RetentionPolicy},
    },
};
use reqwest::StatusCode;
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tokio::time::sleep;
use uuid::Uuid;
use zumi_api::db;

use crate::common::{self, FakeHarness, FakeKeycloak, REDIRECT_URI, Request};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const SOURCE: Uuid = Uuid::from_u128(21);

struct Api {
    keycloak: Arc<FakeKeycloak>,
    harness: Arc<FakeHarness>,
    pool: PgPool,
    address: String,
    nats_url: String,
    jetstream: Context,
    stream: String,
}

impl Api {
    async fn process(&self) -> String {
        let mut config = common::config(
            &self.keycloak,
            &self.harness.url,
            common::search("http://127.0.0.1:9"),
        );

        config.nats.url = Some(self.nats_url.parse().unwrap());
        config
            .nats
            .citations_refresh_stream
            .clone_from(&self.stream);
        let router = common::router(config, self.pool.clone()).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        address
    }

    async fn start(options: PgConnectOptions) -> Self {
        let pool = db::connect(options, "zumi_api", Duration::from_secs(5));
        db::migrate(&pool, "zumi_api").await.unwrap();
        let nats_url = env::var("NATS_URL").expect("NATS_URL names a NATS server with JetStream");

        let mut api = Self {
            keycloak: FakeKeycloak::start().await,
            harness: FakeHarness::start(Vec::new(), Vec::new()).await,
            pool,
            address: String::new(),
            jetstream: jetstream::new(async_nats::connect(&nats_url).await.unwrap()),
            nats_url,
            stream: Uuid::new_v4().to_string(),
        };

        api.address = api.process().await;

        api
    }

    async fn add_stream(&self) {
        self.jetstream
            .create_stream(StreamConfig {
                name: self.stream.clone(),
                subjects: vec![self.stream.clone()],
                retention: RetentionPolicy::WorkQueue,
                duplicate_window: Duration::from_millis(100),
                ..StreamConfig::default()
            })
            .await
            .unwrap();
    }

    async fn sign_in(&self, user: Uuid) {
        let (code, verifier) = self.keycloak.authorize(user);

        let response = reqwest::Client::new()
            .post(format!("http://{}/api/auth/session", self.address))
            .json(&json!({
                "code": code,
                "codeVerifier": verifier,
                "redirectUri": REDIRECT_URI,
            }))
            .send()
            .await
            .unwrap();

        assert_eq!(response.status(), StatusCode::OK);
    }

    async fn publish(&self, message_id: &str, message: String) {
        let mut headers = HeaderMap::new();
        headers.insert(NATS_MESSAGE_ID, message_id);

        self.jetstream
            .publish_with_headers(self.stream.clone(), headers, message.into())
            .await
            .unwrap()
            .await
            .unwrap();
    }

    async fn change(&self, message_id: &str, user: Uuid) {
        self.publish(
            message_id,
            json!({ "userId": user, "sourceId": SOURCE }).to_string(),
        )
        .await;
    }

    async fn until_read(&self) {
        for _ in 0..200 {
            let stream = self.jetstream.get_stream(&self.stream).await.unwrap();

            if stream.cached_info().state.messages == 0 {
                return;
            }

            sleep(Duration::from_millis(50)).await;
        }

        panic!("messages are still in the stream");
    }

    fn sent(&self, path: &str) -> Vec<Request> {
        let mut requests = self.harness.requests();
        requests.retain(|request| request.path == path);

        requests
    }

    fn run_ids(&self) -> Vec<Value> {
        self.sent("/runs")
            .into_iter()
            .map(|request| request.body.unwrap()["runId"].clone())
            .collect()
    }

    async fn delete_stream(&self) {
        self.jetstream.delete_stream(&self.stream).await.unwrap();
    }
}

#[sqlx::test(migrations = false)]
async fn starts_a_refresh_run_as_the_user_once_the_stream_exists(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    sleep(Duration::from_millis(300)).await;

    api.add_stream().await;
    api.change("1", ME).await;
    api.until_read().await;

    let [thread] = api.sent("/threads").try_into().unwrap();
    let [run] = api.sent("/runs").try_into().unwrap();
    let body = run.body.unwrap();

    assert_eq!(
        thread.body.unwrap(),
        json!({ "kind": "background", "subject": "source_refresh" })
    );
    assert_eq!(run.claims["sub"], ME.to_string());
    assert_eq!(run.claims["aud"], "zumi-harness");
    assert_eq!(
        body["forwardedProps"],
        json!({
            "source": "schedule",
            "refresh": SOURCE,
            "approvals": "auto",
            "followUp": "queue",
            "capabilitiesOff": [],
            "alwaysAllowedTools": [],
            "dailyLimit": 5.0,
        })
    );
    assert_eq!(body["messages"][0]["id"], body["runId"]);
    assert_eq!(body["messages"][0]["role"], "user");

    api.delete_stream().await;
}

#[sqlx::test(migrations = false)]
async fn a_message_that_arrives_again_asks_for_the_same_run(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.sign_in(SOMEONE_ELSE).await;
    api.add_stream().await;
    let _second_process = api.process().await;

    api.change("1", ME).await;
    api.until_read().await;
    sleep(Duration::from_millis(300)).await;
    api.change("1", ME).await;
    api.until_read().await;
    api.change("2", ME).await;
    api.until_read().await;
    api.change("3", SOMEONE_ELSE).await;
    api.until_read().await;

    let [first, again, later, theirs] = api.run_ids().try_into().unwrap();

    assert_eq!(first, again);
    assert_ne!(first, later);
    assert_ne!(first, theirs);
    assert_ne!(later, theirs);

    api.delete_stream().await;
}

#[sqlx::test(migrations = false)]
async fn a_refresh_waits_for_the_harness_and_starts_with_the_same_id(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.add_stream().await;
    *api.harness.answer.lock().unwrap() = Some((StatusCode::SERVICE_UNAVAILABLE, "{}"));

    api.change("1", ME).await;
    sleep(Duration::from_millis(600)).await;

    assert!(api.sent("/threads").len() > 1);
    assert_eq!(api.run_ids(), [] as [Value; 0]);

    *api.harness.answer.lock().unwrap() = None;
    api.until_read().await;

    assert_eq!(api.run_ids().len(), 1);

    api.delete_stream().await;
}

#[sqlx::test(migrations = false)]
async fn drops_what_it_cannot_read_and_users_without_a_sign_in(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.sign_in(SOMEONE_ELSE).await;
    api.keycloak.disable(SOMEONE_ELSE);
    api.add_stream().await;

    api.publish("1", "not json".to_owned()).await;
    api.change("2", Uuid::from_u128(3)).await;
    api.change("3", SOMEONE_ELSE).await;
    api.change("4", ME).await;
    api.until_read().await;

    let [run] = api.sent("/runs").try_into().unwrap();

    assert_eq!(run.claims["sub"], ME.to_string());

    api.delete_stream().await;
}
