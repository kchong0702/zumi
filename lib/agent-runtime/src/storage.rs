pub(crate) mod checkpoints;
mod error;
pub(crate) mod events;
pub(crate) mod runs;
pub(crate) mod threads;
mod types;
pub(crate) mod writes;

use std::collections::HashMap;

use anyhow::{Context, bail};
use sqlx::{
    AssertSqlSafe, PgPool,
    migrate::{Migrate, MigrateError, Migrator},
    postgres::{PgConnectOptions, PgPoolOptions},
};

use crate::config::Database;

pub(crate) use error::StorageError;

const MIGRATIONS_TABLE: &str = "_sqlx_migrations";

static MIGRATOR: Migrator = sqlx::migrate!();

#[must_use]
pub fn connect(options: PgConnectOptions, database: &Database) -> PgPool {
    let statement_timeout = database.statement_timeout.as_millis().to_string();
    let keepalive_idle = database.keepalive_idle.as_secs().to_string();

    PgPoolOptions::new()
        .max_connections(database.max_connections)
        .acquire_timeout(database.acquire_timeout)
        .connect_lazy_with(options.options([
            ("search_path", database.schema_name.as_str()),
            ("statement_timeout", statement_timeout.as_str()),
            ("tcp_keepalives_idle", keepalive_idle.as_str()),
        ]))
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

pub async fn check_migrations(pool: &PgPool) -> anyhow::Result<()> {
    let mut connection = pool
        .acquire()
        .await
        .context("failed to connect to the database")?;

    let applied: HashMap<_, _> = connection
        .list_applied_migrations(MIGRATIONS_TABLE)
        .await
        .context("failed to read the applied migrations; run agent-runtime migrate")?
        .into_iter()
        .map(|migration| (migration.version, migration.checksum))
        .collect();

    for migration in MIGRATOR
        .iter()
        .filter(|migration| !migration.migration_type.is_down_migration())
    {
        match applied.get(&migration.version) {
            Some(checksum) if *checksum == migration.checksum => {}
            Some(_) => bail!(
                "migration {} differs from the one applied to the database",
                migration.version
            ),
            None => bail!(
                "migration {} is not applied; run agent-runtime migrate",
                migration.version
            ),
        }
    }

    Ok(())
}
