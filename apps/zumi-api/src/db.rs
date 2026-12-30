use std::time::Duration;

use sqlx::{
    AssertSqlSafe, PgPool,
    migrate::{MigrateError, Migrator},
    postgres::{PgConnectOptions, PgPoolOptions},
};

static MIGRATOR: Migrator = sqlx::migrate!();

#[must_use]
pub fn connect(options: PgConnectOptions, schema: &str, acquire_timeout: Duration) -> PgPool {
    PgPoolOptions::new()
        .acquire_timeout(acquire_timeout)
        .connect_lazy_with(options.options([("search_path", schema)]))
}

pub async fn migrate(pool: &PgPool, schema: &str) -> Result<(), MigrateError> {
    let schema = format!("\"{}\"", schema.replace('"', "\"\""));

    sqlx::query(AssertSqlSafe(format!(
        "CREATE SCHEMA IF NOT EXISTS {schema}"
    )))
    .execute(pool)
    .await?;

    MIGRATOR.run(pool).await
}
