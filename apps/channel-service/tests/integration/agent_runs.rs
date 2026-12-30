use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use uuid::Uuid;

use channel_service::db;

#[sqlx::test(migrations = false)]
async fn only_a_channel_run_has_a_channel_id(_: PgPoolOptions, options: PgConnectOptions) {
    db::migrate(&db::connect(options.clone(), "channel"), "channel")
        .await
        .unwrap();

    let pool = PgPoolOptions::new()
        .connect_with(options.options([("search_path", "channel")]))
        .await
        .unwrap();

    let cases = [
        ("app", None, true),
        ("app", Some(Uuid::new_v4()), false),
        ("whatsapp", Some(Uuid::new_v4()), true),
        ("whatsapp", None, false),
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
