use std::time::Duration;

use sqlx::{
    PgPool,
    migrate::Migrator,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use zumi_api::db;

static MIGRATOR: Migrator = sqlx::migrate!();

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

#[sqlx::test(migrations = false)]
async fn sessions_from_before_connected_accounts_end(
    pool: PgPoolOptions,
    options: PgConnectOptions,
) {
    let db = pool.connect_with(options).await.unwrap();
    MIGRATOR.run_to(20_261_223_120_732, &db).await.unwrap();

    sqlx::query(
        "INSERT INTO sessions (user_id, token_hash, expires_at) \
         VALUES (gen_random_uuid(), 'hash', now() + interval '1 day')",
    )
    .execute(&db)
    .await
    .unwrap();

    MIGRATOR.run(&db).await.unwrap();

    let sessions: i64 = sqlx::query_scalar("SELECT count(*) FROM sessions")
        .fetch_one(&db)
        .await
        .unwrap();

    assert_eq!(sessions, 0);
}
