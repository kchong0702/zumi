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
        let row = sqlx::query!(
            "SELECT user_id, source, status, owner, last_event_id FROM agent_runs WHERE id = $1",
            Uuid::from(id)
        )
        .fetch_optional(&self.pool)
        .await?;

        let Some(row) = row else {
            return Ok(None);
        };

        let last_event_id = EventId::try_from(row.last_event_id)
            .map_err(|error| sqlx::Error::Decode(error.into()))?;

        Ok(Some(AgentRun {
            id,
            user_id: row.user_id,
            source: row
                .source
                .parse::<AgentRunSource>()
                .map_err(|error| sqlx::Error::Decode(error.into()))?,
            status: row
                .status
                .parse::<AgentRunStatus>()
                .map_err(|error| sqlx::Error::Decode(error.into()))?,
            owner: row.owner,
            last_event_id,
        }))
    }

    pub(crate) async fn insert(&self, run: &AgentRun) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO agent_runs (id, user_id, source, status, owner, heartbeat_at)
            VALUES ($1, $2, $3, $4, $5, now())
            ON CONFLICT (id) DO NOTHING",
            Uuid::from(run.id),
            run.user_id,
            <&str>::from(run.source),
            <&str>::from(run.status),
            run.owner
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(crate) async fn update(
        &self,
        run: &AgentRun,
        expected_owner: Option<Uuid>,
    ) -> Result<bool, sqlx::Error> {
        sqlx::query_scalar!(
            r#"
                WITH updated AS (
                    UPDATE agent_runs
                    SET owner = $2,
                        status = CASE WHEN status = 'running' THEN $3 ELSE status END,
                        last_event_id = GREATEST(last_event_id, $4),
                        active_at = CASE
                            WHEN $4 > last_event_id OR (status = 'running' AND $3 <> 'running')
                            THEN now() ELSE active_at
                        END,
                        finished_at = CASE
                            WHEN status = 'running' AND $3 <> 'running' THEN now()
                            ELSE finished_at
                        END,
                        heartbeat_at = now()
                    WHERE id = $1 AND owner IS NOT DISTINCT FROM $5
                    RETURNING 1
                )
                SELECT EXISTS (SELECT 1 FROM updated)
                    OR NOT EXISTS (SELECT 1 FROM agent_runs WHERE id = $1) AS "owned!"
            "#,
            Uuid::from(run.id),
            run.owner,
            <&str>::from(run.status),
            i64::from(run.last_event_id),
            expected_owner
        )
        .fetch_one(&self.pool)
        .await
    }
}
