use std::time::Duration;

use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use zumi_api::schema::Schema;

async fn migrations_table(db: &PgPool) -> Option<String> {
    sqlx::query_scalar("SELECT to_regclass('zumi_api._sqlx_migrations')::text")
        .fetch_one(db)
        .await
        .unwrap()
}

#[sqlx::test(migrations = false)]
async fn migrates_into_its_own_schema_down_and_up_again(
    pool: PgPoolOptions,
    options: PgConnectOptions,
) {
    let db = pool.connect_with(options.clone()).await.unwrap();
    let schema = Schema::connect(options, "zumi_api", Duration::from_secs(5));

    schema.migrate().await.unwrap();
    schema.migrate().await.unwrap();
    let migrated = migrations_table(&db).await;
    schema.undo().await.unwrap();
    schema.migrate().await.unwrap();

    assert_eq!(migrated.as_deref(), Some("zumi_api._sqlx_migrations"));
    assert_eq!(migrations_table(&db).await, migrated);
}
