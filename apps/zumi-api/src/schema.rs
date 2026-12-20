use std::time::Duration;

use sqlx::{
    AssertSqlSafe, PgPool,
    migrate::{MigrateError, Migrator},
    postgres::{PgConnectOptions, PgPoolOptions},
};

static MIGRATOR: Migrator = sqlx::migrate!();

pub struct Schema {
    pool: PgPool,
    name: String,
}

impl Schema {
    #[must_use]
    pub fn connect(options: PgConnectOptions, name: &str, acquire_timeout: Duration) -> Self {
        let pool = PgPoolOptions::new()
            .acquire_timeout(acquire_timeout)
            .connect_lazy_with(options.options([("search_path", name)]));

        Self {
            pool,
            name: name.to_owned(),
        }
    }

    #[must_use]
    pub fn pool(&self) -> PgPool {
        self.pool.clone()
    }

    pub async fn migrate(&self) -> Result<(), MigrateError> {
        let name = format!("\"{}\"", self.name.replace('"', "\"\""));

        sqlx::query(AssertSqlSafe(format!("CREATE SCHEMA IF NOT EXISTS {name}")))
            .execute(&self.pool)
            .await?;

        MIGRATOR.run(&self.pool).await
    }

    pub async fn undo(&self) -> Result<(), MigrateError> {
        MIGRATOR.undo(&self.pool, 0).await
    }
}
