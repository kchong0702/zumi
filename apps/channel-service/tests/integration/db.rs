use sqlx::postgres::{PgConnectOptions, PgPoolOptions};

use channel_service::db;

async fn tables(options: &PgConnectOptions, schema: &str) -> Vec<String> {
    let pool = PgPoolOptions::new()
        .connect_with(options.clone())
        .await
        .unwrap();

    sqlx::query_scalar(
        "SELECT table_name::text FROM information_schema.tables WHERE table_schema = $1 ORDER BY 1",
    )
    .bind(schema)
    .fetch_all(&pool)
    .await
    .unwrap()
}

#[sqlx::test(migrations = false)]
async fn migrates_twice_into_its_own_schema(_: PgPoolOptions, options: PgConnectOptions) {
    let pool = db::connect(options.clone(), "scratch");

    db::migrate(&pool, "scratch").await.unwrap();
    db::migrate(&pool, "scratch").await.unwrap();

    assert_eq!(
        tables(&options, "scratch").await,
        ["_sqlx_migrations", "agent_runs"]
    );
    assert_eq!(tables(&options, "public").await, Vec::<String>::new());
}
