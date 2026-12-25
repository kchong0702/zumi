use std::fmt;

use serde::{Deserialize, Serialize};
use sqlx::{
    AssertSqlSafe, PgPool,
    migrate::{MigrateError, Migrator},
    postgres::{PgConnectOptions, PgPoolOptions},
};
use uuid::Uuid;

use crate::harness::EventId;

static MIGRATOR: Migrator = sqlx::migrate!();

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, sqlx::Type)]
#[serde(transparent)]
#[sqlx(transparent)]
pub struct RunId(Uuid);

impl fmt::Display for RunId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum Source {
    App,
    Channel,
    Schedule,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum RunStatus {
    Running,
    Finished,
    Cancelled,
    Error,
}

#[derive(Debug, Clone)]
pub struct Run {
    pub id: RunId,
    pub user_id: Uuid,
    pub source: Source,
    pub status: RunStatus,
}

#[derive(Clone)]
pub struct Runs {
    pool: PgPool,
    schema: String,
}

impl Runs {
    #[must_use]
    pub fn connect(options: PgConnectOptions, schema: &str) -> Self {
        let pool =
            PgPoolOptions::new().connect_lazy_with(options.options([("search_path", schema)]));

        Self {
            pool,
            schema: schema.to_owned(),
        }
    }

    pub async fn migrate(&self) -> Result<(), MigrateError> {
        let schema = format!("\"{}\"", self.schema.replace('"', "\"\""));

        sqlx::query(AssertSqlSafe(format!(
            "CREATE SCHEMA IF NOT EXISTS {schema}"
        )))
        .execute(&self.pool)
        .await?;

        MIGRATOR.run(&self.pool).await
    }

    pub async fn undo(&self) -> Result<(), MigrateError> {
        MIGRATOR.undo(&self.pool, 0).await
    }

    pub(crate) async fn find(&self, id: RunId) -> Result<Option<Run>, sqlx::Error> {
        sqlx::query_as!(
            Run,
            r#"
                SELECT id AS "id: RunId", user_id, source AS "source: Source",
                    status AS "status: RunStatus"
                FROM agent_runs WHERE id = $1
            "#,
            id as _
        )
        .fetch_optional(&self.pool)
        .await
    }

    pub(crate) async fn insert(&self, run: &Run, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO agent_runs (id, user_id, source, status, owner, heartbeat_at)
            VALUES ($1, $2, $3, $4, $5, now())
            ON CONFLICT (id) DO NOTHING",
            run.id as _,
            run.user_id,
            run.source as _,
            RunStatus::Running as _,
            owner
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(crate) async fn lease(&self, run: &Run, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO agent_runs (id, user_id, source, status, owner, heartbeat_at)
            VALUES ($1, $2, $3, $4, $5, now())
            ON CONFLICT (id) DO UPDATE SET owner = $5, heartbeat_at = now()",
            run.id as _,
            run.user_id,
            run.source as _,
            RunStatus::Running as _,
            owner
        )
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
        sqlx::query_scalar!(
            r#"
                WITH updated AS (
                    UPDATE agent_runs
                    SET last_event_id = GREATEST(last_event_id, $2), active_at = now(),
                        heartbeat_at = now()
                    WHERE id = $1 AND owner = $3
                    RETURNING 1
                )
                SELECT EXISTS (SELECT 1 FROM updated)
                    OR NOT EXISTS (SELECT 1 FROM agent_runs WHERE id = $1) AS "owned!"
            "#,
            id as _,
            event_id as _,
            owner
        )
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
        sqlx::query_scalar!(
            r#"
                WITH updated AS (
                    UPDATE agent_runs
                    SET status = $2, last_event_id = GREATEST(last_event_id, $3), active_at = now(),
                        finished_at = now(), heartbeat_at = now()
                    WHERE id = $1 AND owner = $4
                    RETURNING 1
                )
                SELECT EXISTS (SELECT 1 FROM updated)
                    OR NOT EXISTS (SELECT 1 FROM agent_runs WHERE id = $1) AS "owned!"
            "#,
            id as _,
            status as _,
            event_id as _,
            owner
        )
        .fetch_one(&self.pool)
        .await
    }
}
