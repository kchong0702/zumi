use std::time::Duration;

use sqlx::{
    AssertSqlSafe, PgPool,
    migrate::{MigrateError, Migrator},
    postgres::{PgConnectOptions, PgPoolOptions},
};

static MIGRATOR: Migrator = sqlx::migrate!();

/// The service's Postgres schema and its embedded migrations.
pub struct Schema {
    pool: PgPool,
    name: String,
}

impl Schema {
    /// Connects on first use, with `name` as every connection's search path, waiting at most
    /// `acquire_timeout` for a connection.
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

    /// The pool on the schema.
    #[must_use]
    pub fn pool(&self) -> PgPool {
        self.pool.clone()
    }

    /// Creates the schema when missing and applies the migrations it hasn't had yet.
    ///
    /// # Errors
    ///
    /// Fails when Postgres can't be reached or a migration fails.
    pub async fn migrate(&self) -> Result<(), MigrateError> {
        let name = format!("\"{}\"", self.name.replace('"', "\"\""));
        sqlx::query(AssertSqlSafe(format!("CREATE SCHEMA IF NOT EXISTS {name}")))
            .execute(&self.pool)
            .await?;
        MIGRATOR.run(&self.pool).await
    }

    /// Reverts every applied migration that has a down script.
    ///
    /// # Errors
    ///
    /// Fails when Postgres can't be reached or a migration fails.
    pub async fn undo(&self) -> Result<(), MigrateError> {
        MIGRATOR.undo(&self.pool, 0).await
    }
}
