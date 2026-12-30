use sqlx::{
    AssertSqlSafe, PgPool,
    migrate::{MigrateError, Migrator},
    postgres::{PgConnectOptions, PgPoolOptions},
};
use uuid::Uuid;

use crate::domain::{AgentRun, AgentRunId, AgentRunStatus, EventId};

static MIGRATOR: Migrator = sqlx::migrate!();

/// The service's tables in one Postgres schema.
#[derive(Clone)]
pub struct AgentRunRepository {
    pool: PgPool,
    schema: String,
}

impl AgentRunRepository {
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

    pub(crate) async fn find(&self, id: AgentRunId) -> Result<Option<AgentRun>, sqlx::Error> {
        sqlx::query_as("SELECT id, user_id, source, status FROM agent_runs WHERE id = $1")
            .bind(id)
            .fetch_optional(&self.pool)
            .await
    }

    pub(crate) async fn insert(&self, run: &AgentRun, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO agent_runs (id, user_id, source, status, owner, heartbeat_at)
            VALUES ($1, $2, $3, $4, $5, now())
            ON CONFLICT (id) DO NOTHING",
        )
        .bind(run.id)
        .bind(run.user_id)
        .bind(run.source)
        .bind(AgentRunStatus::Running)
        .bind(owner)
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(crate) async fn lease(&self, id: AgentRunId, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query("UPDATE agent_runs SET owner = $2, heartbeat_at = now() WHERE id = $1")
            .bind(id)
            .bind(owner)
            .execute(&self.pool)
            .await?;

        Ok(())
    }

    pub(crate) async fn relayed(
        &self,
        id: AgentRunId,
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
        id: AgentRunId,
        status: AgentRunStatus,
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
