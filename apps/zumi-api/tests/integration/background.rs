use std::time::Duration;

use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::time::timeout;
use zumi_api::{background::Background, schema::Schema};

use crate::common::{self, FakeKeycloak};

#[sqlx::test(migrations = false)]
async fn stops_every_loop_with_the_service(_: PgPoolOptions, options: PgConnectOptions) {
    let schema = Schema::connect(options, "zumi_api", Duration::from_secs(5));
    schema.migrate().await.unwrap();

    let config = common::config(
        &*FakeKeycloak::start().await,
        "http://127.0.0.1:9",
        common::search("http://127.0.0.1:9"),
    );

    let background = Background::default();
    let _router = common::router_with(config, schema.pool(), &background).unwrap();

    timeout(Duration::from_secs(5), background.shutdown())
        .await
        .expect("every loop stopped");
}
