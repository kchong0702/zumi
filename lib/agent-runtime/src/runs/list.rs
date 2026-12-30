use sqlx::{PgConnection, PgPool};
use time::OffsetDateTime;

use crate::domain::{CancelReason, MultitaskStrategy, Run, RunId, RunStatus, ThreadId};

use super::error::RunsError;

const NANOS_PER_MICRO: i128 = 1_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Cursor {
    created_at: OffsetDateTime,
    id: RunId,
}

impl Cursor {
    pub(crate) fn parse(token: &str) -> Option<Self> {
        let (micros, id) = token.split_once('_')?;
        let nanos = micros.parse::<i128>().ok()?.checked_mul(NANOS_PER_MICRO)?;

        Some(Self {
            created_at: OffsetDateTime::from_unix_timestamp_nanos(nanos).ok()?,
            id: id.parse().ok()?,
        })
    }

    pub(crate) fn token(self) -> String {
        let micros = self.created_at.unix_timestamp_nanos() / NANOS_PER_MICRO;

        format!("{micros}_{}", self.id)
    }
}

#[derive(Debug, Default)]
pub(crate) struct Filter {
    pub thread_ids: Vec<ThreadId>,
    pub run_ids: Vec<RunId>,
    pub statuses: Vec<RunStatus>,
    pub graph_ids: Vec<String>,
    pub created_before: Option<OffsetDateTime>,
    pub latest_per_thread: bool,
    pub after: Option<Cursor>,
    pub page_size: u16,
}

pub(crate) async fn find(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<Option<Run>, sqlx::Error> {
    sqlx::query_as!(
        Run,
        r#"
            SELECT r.id AS "id: RunId", r.thread_id AS "thread_id: ThreadId", r.graph_id,
                r.status AS "status: RunStatus",
                r.multitask_strategy AS "multitask_strategy: MultitaskStrategy", r.yields,
                r.attempt, r.drains, r.cancel_reason AS "cancel_reason: CancelReason",
                r.error_code, r.error, r.result, r.taken_by AS "taken_by: RunId", r.traceparent,
                r.created_at, r.started_at, r.ended_at
            FROM runs r
            JOIN threads t ON t.id = r.thread_id
            WHERE r.id = $1 AND t.status <> 'deleted'
        "#,
        run_id as RunId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn get(
    pool: &PgPool,
    run_id: RunId,
    include_input: bool,
) -> Result<(Run, Option<Vec<u8>>), RunsError> {
    let mut connection = pool.acquire().await?;

    let run = find(&mut connection, run_id)
        .await?
        .ok_or(RunsError::RunNotFound)?;

    if !include_input {
        return Ok((run, None));
    }

    let input = sqlx::query_scalar!("SELECT input FROM runs WHERE id = $1", run_id as RunId)
        .fetch_optional(&mut *connection)
        .await?;

    Ok((run, input))
}

pub(crate) async fn list(
    pool: &PgPool,
    filter: &Filter,
) -> Result<(Vec<Run>, Option<Cursor>), sqlx::Error> {
    let mut runs = sqlx::query_as!(
        Run,
        r#"
            SELECT r.id AS "id: RunId", r.thread_id AS "thread_id: ThreadId", r.graph_id,
                r.status AS "status: RunStatus",
                r.multitask_strategy AS "multitask_strategy: MultitaskStrategy", r.yields,
                r.attempt, r.drains, r.cancel_reason AS "cancel_reason: CancelReason",
                r.error_code, r.error, r.result, r.taken_by AS "taken_by: RunId", r.traceparent,
                r.created_at, r.started_at, r.ended_at
            FROM runs r
            JOIN threads t ON t.id = r.thread_id
            WHERE t.status <> 'deleted'
                AND (cardinality($1::uuid[]) = 0 OR r.thread_id = ANY($1))
                AND (cardinality($2::uuid[]) = 0 OR r.id = ANY($2))
                AND (cardinality($3::text[]) = 0 OR r.status = ANY($3))
                AND (cardinality($4::text[]) = 0 OR r.graph_id = ANY($4))
                AND ($5::timestamptz IS NULL OR r.created_at < $5)
                AND ($6::timestamptz IS NULL OR (r.created_at, r.id) < ($6, $7))
                AND (NOT $8 OR NOT EXISTS (
                    SELECT 1 FROM runs newer
                    WHERE newer.thread_id = r.thread_id
                        AND (newer.created_at, newer.id) > (r.created_at, r.id)
                ))
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT $9
        "#,
        &filter.thread_ids as &[ThreadId],
        &filter.run_ids as &[RunId],
        &filter.statuses as &[RunStatus],
        &filter.graph_ids,
        filter.created_before,
        filter.after.map(|cursor| cursor.created_at),
        filter.after.map(|cursor| cursor.id) as Option<RunId>,
        filter.latest_per_thread,
        i64::from(filter.page_size) + 1
    )
    .fetch_all(pool)
    .await?;

    let page_size = usize::from(filter.page_size);
    let more = runs.len() > page_size;
    runs.truncate(page_size);

    let next = runs.last().filter(|_| more).map(|run| Cursor {
        created_at: run.created_at,
        id: run.id,
    });

    Ok((runs, next))
}
