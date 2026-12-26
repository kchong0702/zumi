use std::time::Duration;

use sqlx::{
    PgPool,
    migrate::Migrator,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use zumi_api::schema::Schema;

static MIGRATOR: Migrator = sqlx::migrate!();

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

#[sqlx::test(migrations = false)]
async fn sessions_from_before_connected_accounts_end(
    pool: PgPoolOptions,
    options: PgConnectOptions,
) {
    let db = pool.connect_with(options).await.unwrap();
    MIGRATOR.run_to(20_261_223_120_732, &db).await.unwrap();

    sqlx::query(
        "INSERT INTO app_sessions (user_id, token_hash, expires_at) \
         VALUES (gen_random_uuid(), 'hash', now() + interval '1 day')",
    )
    .execute(&db)
    .await
    .unwrap();

    MIGRATOR.run(&db).await.unwrap();

    let sessions: i64 = sqlx::query_scalar("SELECT count(*) FROM app_sessions")
        .fetch_one(&db)
        .await
        .unwrap();

    assert_eq!(sessions, 0);
}
