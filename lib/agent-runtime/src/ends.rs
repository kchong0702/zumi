mod error;

use std::time::Duration;

use sqlx::PgPool;
use tokio::time::{Instant, sleep};
use tokio_util::sync::CancellationToken;
use tonic::{Request, Response, Status};

use crate::{
    domain::{CancelReason, MultitaskStrategy, Run, RunId, RunStatus, ThreadId},
    proto::{
        self, AcknowledgeEndedRunsRequest, AcknowledgeEndedRunsResponse, PullEndedRunsRequest,
        PullEndedRunsResponse, parse_id,
    },
    signals::{self, Channel, Signals},
    threads::purge,
};

pub use error::EndsError;

async fn take_due(
    pool: &PgPool,
    graph_ids: &[String],
    limit: i64,
    retry_after: Duration,
) -> Result<Vec<Run>, sqlx::Error> {
    sqlx::query_as!(
        Run,
        r#"
            UPDATE runs
            SET end_due_at = now() + make_interval(secs => $3)
            WHERE id IN (
                SELECT id FROM runs
                WHERE end_due_at <= now() AND graph_id = ANY($1)
                ORDER BY end_due_at, id
                LIMIT $2
                FOR NO KEY UPDATE SKIP LOCKED
            )
            RETURNING id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus",
                multitask_strategy AS "multitask_strategy: MultitaskStrategy", yields, attempt,
                drains, cancel_reason AS "cancel_reason: CancelReason", error_code, error, result,
                taken_by AS "taken_by: RunId", traceparent, created_at, started_at, ended_at
        "#,
        graph_ids,
        limit,
        retry_after.as_secs_f64()
    )
    .fetch_all(pool)
    .await
}

async fn settle(pool: &PgPool, run_ids: &[RunId]) -> Result<(), EndsError> {
    let mut transaction = pool.begin().await?;

    let deleted_threads = sqlx::query_scalar!(
        r#"
            SELECT t.id AS "id: ThreadId"
            FROM threads t
            WHERE t.status = 'deleted'
                AND t.id IN (SELECT r.thread_id FROM runs r WHERE r.id = ANY($1))
            ORDER BY t.id
            FOR UPDATE
        "#,
        run_ids as &[RunId]
    )
    .fetch_all(&mut *transaction)
    .await?;

    sqlx::query!(
        "UPDATE runs SET end_due_at = NULL WHERE id = ANY($1) AND end_due_at IS NOT NULL",
        run_ids as &[RunId]
    )
    .execute(&mut *transaction)
    .await?;

    purge(&mut transaction, &deleted_threads).await?;

    transaction.commit().await?;

    Ok(())
}

#[derive(Clone)]
pub struct EndsService {
    pool: PgPool,
    signals: Signals,
    retry_after: Duration,
    poll_interval: Duration,
    stopping: CancellationToken,
}

impl EndsService {
    #[must_use]
    pub fn new(
        pool: PgPool,
        signals: Signals,
        retry_after: Duration,
        poll_interval: Duration,
        stopping: CancellationToken,
    ) -> Self {
        Self {
            pool,
            signals,
            retry_after,
            poll_interval,
            stopping,
        }
    }

    async fn take(
        &self,
        graph_ids: &[String],
        limit: i64,
        wait: Duration,
    ) -> Result<Vec<Run>, EndsError> {
        let deadline = Instant::now() + wait;
        let mut receiver = self.signals.subscribe();

        loop {
            let runs = take_due(&self.pool, graph_ids, limit, self.retry_after).await?;
            let remaining = deadline.saturating_duration_since(Instant::now());

            if !runs.is_empty() || remaining.is_zero() || self.stopping.is_cancelled() {
                return Ok(runs);
            }

            tokio::select! {
                () = signals::next(&mut receiver, Channel::Ends, |graph_id| {
                    graph_ids.iter().any(|id| id == graph_id)
                }) => {}
                () = sleep(remaining.min(self.poll_interval)) => {}
                () = self.stopping.cancelled() => {}
            }
        }
    }
}

impl EndsService {
    pub(crate) async fn pull(
        &self,
        request: Request<PullEndedRunsRequest>,
    ) -> Result<Response<PullEndedRunsResponse>, Status> {
        let request = request.into_inner();

        if request.graph_ids.is_empty() {
            return Err(Status::invalid_argument("graph_ids must not be empty"));
        }

        if request.limit < 1 {
            return Err(Status::invalid_argument("limit must be at least 1"));
        }

        let wait = request
            .wait
            .map(Duration::try_from)
            .transpose()
            .map_err(|_| Status::invalid_argument("wait must not be negative"))?
            .unwrap_or_default();

        let runs = self
            .take(&request.graph_ids, i64::from(request.limit), wait)
            .await?;

        let retry_after = prost_types::Duration::try_from(self.retry_after)
            .map_err(|_| Status::internal("ends.retry_after is too long to send"))?;

        Ok(Response::new(PullEndedRunsResponse {
            runs: runs.into_iter().map(proto::Run::from).collect(),
            retry_after: Some(retry_after),
        }))
    }

    pub(crate) async fn acknowledge(
        &self,
        request: Request<AcknowledgeEndedRunsRequest>,
    ) -> Result<Response<AcknowledgeEndedRunsResponse>, Status> {
        let run_ids: Vec<RunId> = request
            .get_ref()
            .run_ids
            .iter()
            .map(|id| parse_id("run_ids", id))
            .collect::<Result<_, _>>()?;

        settle(&self.pool, &run_ids).await?;

        Ok(Response::new(AcknowledgeEndedRunsResponse {}))
    }
}
