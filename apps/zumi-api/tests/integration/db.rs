use std::time::Duration;

use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use zumi_api::db;

async fn migrations_table(db: &PgPool) -> Option<String> {
    sqlx::query_scalar("SELECT to_regclass('zumi_api._sqlx_migrations')::text")
        .fetch_one(db)
        .await
        .unwrap()
}

#[sqlx::test(migrations = false)]
async fn migrates_twice_into_its_own_schema(pool: PgPoolOptions, options: PgConnectOptions) {
    let admin = pool.connect_with(options.clone()).await.unwrap();
    let zumi_api = db::connect(options, "zumi_api", Duration::from_secs(5));

    db::migrate(&zumi_api, "zumi_api").await.unwrap();
    db::migrate(&zumi_api, "zumi_api").await.unwrap();

    assert_eq!(
        migrations_table(&admin).await.as_deref(),
        Some("zumi_api._sqlx_migrations")
    );
}
