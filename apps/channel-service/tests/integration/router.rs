use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};

use crate::common::{
    Env,
    fakes::{FakeHarness, Script},
};

#[sqlx::test(migrations = false)]
async fn answers_the_health_check(_: PgPoolOptions, options: PgConnectOptions) {
    let env = Env::start(options, FakeHarness::start(Script::default()).await, |_| {}).await;

    let response = reqwest::get(format!("http://{}/health", env.address))
        .await
        .unwrap();

    assert_eq!(response.status(), 200);
    assert_eq!(
        response.json::<Value>().await.unwrap(),
        json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") })
    );
}
