use std::fmt;

use serde::{Deserialize, Serialize};
use sqlx::{
    AssertSqlSafe, FromRow, PgPool,
    migrate::{MigrateError, Migrator},
    postgres::{PgConnectOptions, PgPoolOptions},
};
use uuid::Uuid;

use crate::harness::EventId;

static MIGRATOR: Migrator = sqlx::migrate!();

/// A run's id: the app's message id, which is also the harness's `runId`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, sqlx::Type)]
#[serde(transparent)]
#[sqlx(transparent)]
pub struct RunId(Uuid);

impl fmt::Display for RunId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

/// Where a run came from: the app, a chat channel, or a schedule.
#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum Source {
    App,
    Channel,
    Schedule,
}

/// Where a run is in its life.
#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum RunStatus {
    Running,
    Finished,
    Cancelled,
    Error,
}

/// A run the service relays, as `agent_runs` records it.
#[derive(Debug, Clone, FromRow)]
pub struct Run {
    pub id: RunId,
    pub user_id: Uuid,
    pub agent: String,
    pub source: Source,
    pub status: RunStatus,
}

/// The service's tables in one Postgres schema.
#[derive(Clone)]
pub struct Runs {
    pool: PgPool,
    schema: String,
}

impl Runs {
    /// Connects on first use, with `schema` as every connection's search path.
    #[must_use]
    pub fn connect(options: PgConnectOptions, schema: &str) -> Self {
        let pool =
            PgPoolOptions::new().connect_lazy_with(options.options([("search_path", schema)]));
        Self {
            pool,
            schema: schema.to_owned(),
        }
    }

    /// Creates the schema when missing and applies the migrations it hasn't had yet.
    ///
    /// # Errors
    ///
    /// Fails when Postgres can't be reached or a migration fails.
    pub async fn migrate(&self) -> Result<(), MigrateError> {
        let schema = format!("\"{}\"", self.schema.replace('"', "\"\""));
        sqlx::query(AssertSqlSafe(format!(
            "CREATE SCHEMA IF NOT EXISTS {schema}"
        )))
        .execute(&self.pool)
        .await?;
        MIGRATOR.run(&self.pool).await
    }

    /// Reverts every migration, dropping the service's tables.
    ///
    /// # Errors
    ///
    /// Fails when Postgres can't be reached or a migration fails.
    pub async fn undo(&self) -> Result<(), MigrateError> {
        MIGRATOR.undo(&self.pool, 0).await
    }

    pub(crate) async fn find(&self, id: RunId) -> Result<Option<Run>, sqlx::Error> {
        sqlx::query_as("SELECT id, user_id, agent, source, status FROM agent_runs WHERE id = $1")
            .bind(id)
            .fetch_optional(&self.pool)
            .await
    }

    pub(crate) async fn insert(&self, run: &Run, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO agent_runs (id, user_id, source, agent, status, owner, heartbeat_at)
            VALUES ($1, $2, $3, $4, $5, $6, now())
            ON CONFLICT (id) DO NOTHING",
        )
        .bind(run.id)
        .bind(run.user_id)
        .bind(run.source)
        .bind(&run.agent)
        .bind(RunStatus::Running)
        .bind(owner)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub(crate) async fn claim(&self, id: RunId, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query("UPDATE agent_runs SET owner = $2, heartbeat_at = now() WHERE id = $1")
            .bind(id)
            .bind(owner)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    pub(crate) async fn relayed(
        &self,
        id: RunId,
        event_id: EventId,
        owner: Uuid,
    ) -> Result<bool, sqlx::Error> {
        sqlx::query_scalar(
            "WITH updated AS (
                UPDATE agent_runs
                SET last_event_id = GREATEST(last_event_id, $2), active_at = now(), heartbeat_at = now()
                WHERE id = $1 AND owner = $3
                RETURNING 1
            )
            SELECT EXISTS (SELECT 1 FROM updated) OR NOT EXISTS (SELECT 1 FROM agent_runs WHERE id = $1)",
        )
        .bind(id)
        .bind(event_id)
        .bind(owner)
        .fetch_one(&self.pool)
        .await
    }

    pub(crate) async fn finish(
        &self,
        id: RunId,
        status: RunStatus,
        event_id: EventId,
        owner: Uuid,
    ) -> Result<bool, sqlx::Error> {
        sqlx::query_scalar(
            "WITH updated AS (
                UPDATE agent_runs
                SET status = $2, last_event_id = GREATEST(last_event_id, $3), active_at = now(),
                    finished_at = now(), heartbeat_at = now()
                WHERE id = $1 AND owner = $4
                RETURNING 1
            )
            SELECT EXISTS (SELECT 1 FROM updated) OR NOT EXISTS (SELECT 1 FROM agent_runs WHERE id = $1)",
        )
        .bind(id)
        .bind(status)
        .bind(event_id)
        .bind(owner)
        .fetch_one(&self.pool)
        .await
    }
}
