use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use uuid::Uuid;

use channel_service::agent_runs::AgentRunRepository;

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
async fn migrates_up_down_and_up_again(_: PgPoolOptions, options: PgConnectOptions) {
    let runs = AgentRunRepository::connect(options.clone(), "scratch");

    runs.migrate().await.unwrap();

    assert_eq!(
        tables(&options, "scratch").await,
        ["_sqlx_migrations", "agent_runs"]
    );

    runs.migrate().await.unwrap();

    runs.undo().await.unwrap();

    assert_eq!(tables(&options, "scratch").await, ["_sqlx_migrations"]);

    runs.migrate().await.unwrap();

    assert_eq!(
        tables(&options, "scratch").await,
        ["_sqlx_migrations", "agent_runs"]
    );
    assert_eq!(tables(&options, "public").await, Vec::<String>::new());
}

#[sqlx::test(migrations = false)]
async fn only_a_channel_run_has_a_channel_id(_: PgPoolOptions, options: PgConnectOptions) {
    AgentRunRepository::connect(options.clone(), "channel")
        .migrate()
        .await
        .unwrap();

    let pool = PgPoolOptions::new()
        .connect_with(options.options([("search_path", "channel")]))
        .await
        .unwrap();

    let cases = [
        ("app", None, true),
        ("app", Some(Uuid::new_v4()), false),
        ("schedule", None, true),
        ("channel", Some(Uuid::new_v4()), true),
        ("channel", None, false),
        ("email", None, false),
    ];

    for (source, channel_id, accepted) in cases {
        let inserted = sqlx::query(
            "INSERT INTO agent_runs (id, user_id, source, channel_id, status) VALUES ($1, $2, $3, $4, 'running')",
        )
        .bind(Uuid::new_v4())
        .bind(Uuid::new_v4())
        .bind(source)
        .bind(channel_id)
        .execute(&pool)
        .await;

        assert_eq!(
            inserted.is_ok(),
            accepted,
            "source {source} with channel_id {channel_id:?}"
        );
    }
}
