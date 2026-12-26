use jiff_sqlx::Timestamp;
use reqwest::Method;
use serde::Deserialize;
use serde_json::json;
use sqlx::types;
use tracing::{Instrument, info_span};
use uuid::Uuid;

use super::{Error, RunState, Schedules, When, next_run};
use crate::auth;

struct Due {
    id: Uuid,
    user_id: Uuid,
    task: String,
    timezone: String,
    run_id: Uuid,
}

#[derive(Deserialize)]
struct GeneralThread {
    id: Uuid,
}

impl Schedules {
    async fn lease_retry(&self) -> Result<Option<Due>, sqlx::Error> {
        sqlx::query_as!(
            Due,
            r#"
                UPDATE schedule_runs SET attempts = attempts + 1, run_after = now() + $1
                FROM schedules
                WHERE schedules.id = schedule_id AND schedule_runs.id = (
                    SELECT id FROM schedule_runs WHERE run_after <= now()
                    ORDER BY run_after LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                RETURNING schedule_runs.id AS run_id, schedules.id, user_id, task, timezone
            "#,
            self.config.retry_every as _
        )
        .fetch_optional(&self.pool)
        .await
    }

    async fn lease_due(&self) -> Result<Option<Due>, sqlx::Error> {
        let mut transaction = self.pool.begin().await?;

        let Some(row) = sqlx::query!(
            r#"
                SELECT
                    id, user_id, task, timing AS "timing: types::Json<When>", timezone,
                    now() AS "read_at!: Timestamp"
                FROM schedules
                WHERE next_run_at <= now() AND NOT EXISTS (
                    SELECT FROM schedule_runs
                    WHERE schedule_id = schedules.id AND status = 'starting'
                )
                ORDER BY next_run_at LIMIT 1 FOR UPDATE SKIP LOCKED
            "#
        )
        .fetch_optional(&mut *transaction)
        .await?
        else {
            return Ok(None);
        };

        let run_id = Uuid::from_u128(rand::random());

        sqlx::query!(
            "INSERT INTO schedule_runs (id, schedule_id, status, attempts, run_after) \
             VALUES ($1, $2, 'starting', 1, now() + $3)",
            run_id,
            row.id,
            self.config.retry_every as _
        )
        .execute(&mut *transaction)
        .await?;

        sqlx::query!(
            "UPDATE schedules SET next_run_at = $2 WHERE id = $1",
            row.id,
            next_run(&row.timing, &row.timezone, row.read_at).ok() as _
        )
        .execute(&mut *transaction)
        .await?;

        transaction.commit().await?;

        Ok(Some(Due {
            id: row.id,
            user_id: row.user_id,
            task: row.task,
            timezone: row.timezone,
            run_id,
        }))
    }

    async fn lease(&self) -> Result<Option<Due>, sqlx::Error> {
        match self.lease_retry().await? {
            Some(due) => Ok(Some(due)),
            None => self.lease_due().await,
        }
    }

    async fn start_run(&self, due: &Due) -> Result<(), Error> {
        let user = self.auth.user(due.user_id).await?;

        let thread: GeneralThread = self
            .history
            .send(
                &user,
                self.history
                    .request(Method::POST, "threads")
                    .json(&json!({ "kind": "general" })),
            )
            .await?;

        self.history
            .response(
                &user,
                self.history.request(Method::POST, "runs").json(&json!({
                    "threadId": thread.id,
                    "runId": due.run_id,
                    "messages": [{ "id": due.run_id, "role": "user", "content": due.task }],
                    "state": {},
                    "tools": [],
                    "context": [],
                    "forwardedProps": { "source": "schedule", "timezone": due.timezone },
                })),
            )
            .await?;

        Ok(())
    }

    async fn start(&self, due: Due) -> Result<(), sqlx::Error> {
        let state = match self.start_run(&due).await {
            Ok(()) => RunState::Started,
            Err(Error::Auth(auth::Error::SignInNeeded | auth::Error::AccessEnded)) => {
                RunState::SignInNeeded
            }
            Err(error) => {
                tracing::warn!(%error, schedule = %due.id, run = %due.run_id, "a job did not start");
                return Ok(());
            }
        };

        sqlx::query!(
            "UPDATE schedule_runs SET status = $2, run_after = NULL WHERE id = $1",
            due.run_id,
            state as _
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(super) async fn start_due(&self) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "UPDATE schedule_runs SET status = 'unavailable', run_after = NULL \
             WHERE run_after <= now() AND attempts >= $1",
            self.config.start_attempts
        )
        .execute(&self.pool)
        .await?;

        while let Some(due) = self.lease().await? {
            let schedules = self.clone();
            let span = info_span!("scheduled run", schedule = %due.id, run_id = %due.run_id);

            let starting = async move {
                if let Err(error) = schedules.start(due).await {
                    tracing::error!(%error, "a job's start could not be recorded");
                }
            };

            self.tasks.spawn(starting.instrument(span));
        }

        Ok(())
    }
}
