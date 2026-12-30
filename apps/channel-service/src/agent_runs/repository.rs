use sqlx::PgPool;
use uuid::Uuid;

use crate::domain::{AgentRun, AgentRunId, AgentRunSource, AgentRunStatus, EventId};

#[derive(Clone)]
pub struct AgentRunRepository {
    pool: PgPool,
}

impl AgentRunRepository {
    #[must_use]
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub(crate) async fn find(&self, id: AgentRunId) -> Result<Option<AgentRun>, sqlx::Error> {
        sqlx::query_as!(
            AgentRun,
            r#"
                SELECT id AS "id: AgentRunId", user_id, source AS "source: AgentRunSource",
                    status AS "status: AgentRunStatus"
                FROM agent_runs WHERE id = $1
            "#,
            id as _
        )
        .fetch_optional(&self.pool)
        .await
    }

    pub(crate) async fn insert(&self, run: &AgentRun, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO agent_runs (id, user_id, source, status, owner, heartbeat_at)
            VALUES ($1, $2, $3, $4, $5, now())
            ON CONFLICT (id) DO NOTHING",
            run.id as _,
            run.user_id,
            run.source as _,
            AgentRunStatus::Running as _,
            owner
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(crate) async fn lease(&self, id: AgentRunId, owner: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "UPDATE agent_runs SET owner = $2, heartbeat_at = now() WHERE id = $1",
            id as _,
            owner
        )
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
        id: AgentRunId,
        status: AgentRunStatus,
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
