use std::{collections::HashMap, time::Duration};

use sqlx::{PgConnection, PgPool};
use time::OffsetDateTime;

use crate::{
    db::signals::{self, Channel},
    domain::{CancelReason, Ending, Lease, MultitaskStrategy, Run, RunId, RunStatus, ThreadId},
    proto::run::v1::TakenRun,
};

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

#[derive(Debug, Clone)]
pub(crate) struct LockedRun {
    pub id: RunId,
    pub thread_id: ThreadId,
    pub graph_id: String,
    pub status: RunStatus,
    pub yields: bool,
}

#[derive(Debug, Clone)]
pub(crate) struct NewRun {
    pub id: RunId,
    pub thread_id: ThreadId,
    pub graph_id: String,
    pub input: Vec<u8>,
    pub multitask_strategy: MultitaskStrategy,
    pub yields: bool,
    pub interrupted_by: Option<RunId>,
    pub traceparent: Option<String>,
}

#[derive(Debug, Clone)]
pub(crate) struct QueuedRun {
    pub id: RunId,
    pub graph_id: String,
    pub multitask_strategy: MultitaskStrategy,
}

#[derive(Debug, Clone)]
pub(crate) struct QueuedSteer {
    pub id: RunId,
    pub graph_id: String,
    pub input: Vec<u8>,
}

#[derive(Debug, Clone)]
pub(crate) struct RunningRun {
    pub run: LockedRun,
    pub attempt: i32,
    pub drains: i32,
    pub cancel_reason: Option<CancelReason>,
    pub expired: bool,
}

#[derive(Debug, Clone)]
pub(crate) struct ClaimedRun {
    pub lease: Lease,
    pub thread_id: ThreadId,
    pub input: Vec<u8>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct CancelState {
    pub attempt: i32,
    pub status: RunStatus,
    pub cancel_reason: Option<CancelReason>,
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

pub(crate) async fn lock_run(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<Option<LockedRun>, sqlx::Error> {
    sqlx::query_as!(
        LockedRun,
        r#"
            SELECT id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus", yields
            FROM runs
            WHERE id = $1
            FOR NO KEY UPDATE
        "#,
        run_id as RunId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn lock_active_run(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<LockedRun>, sqlx::Error> {
    sqlx::query_as!(
        LockedRun,
        r#"
            SELECT id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus", yields
            FROM runs
            WHERE thread_id = $1 AND status IN ('pending', 'running')
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn lock_unended_runs(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Vec<LockedRun>, sqlx::Error> {
    sqlx::query_as!(
        LockedRun,
        r#"
            SELECT id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus", yields
            FROM runs
            WHERE thread_id = $1 AND status IN ('queued', 'pending', 'running')
            ORDER BY id
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_all(connection)
    .await
}

pub(crate) async fn set_pending(
    connection: &mut PgConnection,
    run_id: RunId,
    graph_id: &str,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE runs SET status = 'pending' WHERE id = $1",
        run_id as RunId
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Pending, graph_id).await?;
    signals::notify(connection, Channel::Events, &run_id.to_string()).await
}

pub(crate) async fn lock_next_queued(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<QueuedRun>, sqlx::Error> {
    sqlx::query_as!(
        QueuedRun,
        r#"
            SELECT id AS "id: RunId", graph_id,
                multitask_strategy AS "multitask_strategy: MultitaskStrategy"
            FROM runs
            WHERE thread_id = $1 AND status = 'queued'
            ORDER BY multitask_strategy = 'interrupt' DESC, yields, created_at, id
            LIMIT 1
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn set_ended(
    connection: &mut PgConnection,
    run: &LockedRun,
    ending: &Ending,
) -> Result<bool, sqlx::Error> {
    let ended = sqlx::query!(
        r#"
            UPDATE runs
            SET status = $2,
                cancel_reason = CASE
                    WHEN $2 <> 'cancelled' THEN NULL
                    WHEN $4::uuid IS NOT NULL THEN $3
                    ELSE coalesce(cancel_reason, $3)
                END,
                taken_by = $4,
                error_code = $5,
                error = $6,
                result = $7,
                heartbeat_at = NULL,
                ended_at = now(),
                end_due_at = now()
            WHERE id = $1 AND status IN ('queued', 'pending', 'running')
        "#,
        run.id as RunId,
        ending.status as RunStatus,
        ending.cancel_reason as Option<CancelReason>,
        ending.taken_by as Option<RunId>,
        ending.error_code,
        ending.error,
        ending.result
    )
    .execute(&mut *connection)
    .await?
    .rows_affected();

    if ended == 0 {
        return Ok(false);
    }

    signals::notify(connection, Channel::EndedRuns, &run.graph_id).await?;
    signals::notify(connection, Channel::Events, &run.id.to_string()).await?;

    Ok(true)
}

pub(crate) async fn request_stop(
    connection: &mut PgConnection,
    run_id: RunId,
    reason: CancelReason,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        r#"
            UPDATE runs
            SET cancel_reason = CASE
                WHEN $2 = 'requested' THEN $2
                ELSE coalesce(cancel_reason, $2)
            END
            WHERE id = $1
        "#,
        run_id as RunId,
        reason as CancelReason
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Cancels, &run_id.to_string()).await
}

pub(crate) async fn set_queued(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        r#"
            UPDATE runs
            SET status = 'queued', heartbeat_at = NULL, cancel_reason = NULL,
                drains = drains + CASE WHEN status = 'running' THEN 1 ELSE 0 END
            WHERE id = $1
        "#,
        run_id as RunId
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Events, &run_id.to_string()).await
}

pub(crate) async fn thread_id_of(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<Option<ThreadId>, sqlx::Error> {
    sqlx::query_scalar!(
        r#"SELECT thread_id AS "thread_id: ThreadId" FROM runs WHERE id = $1"#,
        run_id as RunId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn insert(
    connection: &mut PgConnection,
    run: &NewRun,
) -> Result<bool, sqlx::Error> {
    let inserted = sqlx::query!(
        r#"
            INSERT INTO runs (id, thread_id, graph_id, status, multitask_strategy, yields, input,
                traceparent)
            VALUES ($1, $2, $3, 'queued', $4, $5, $6, $7)
            ON CONFLICT (id) DO NOTHING
        "#,
        run.id as RunId,
        run.thread_id as ThreadId,
        run.graph_id,
        run.multitask_strategy as MultitaskStrategy,
        run.yields,
        run.input,
        run.traceparent
    )
    .execute(connection)
    .await?
    .rows_affected();

    Ok(inserted == 1)
}

pub(crate) async fn update_input(
    connection: &mut PgConnection,
    run_id: RunId,
    input: &[u8],
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE runs SET input = $2 WHERE id = $1",
        run_id as RunId,
        input
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn set_interrupt(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE runs SET multitask_strategy = 'interrupt' WHERE id = $1",
        run_id as RunId
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn find_input(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<Option<Vec<u8>>, sqlx::Error> {
    sqlx::query_scalar!("SELECT input FROM runs WHERE id = $1", run_id as RunId)
        .fetch_optional(connection)
        .await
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

pub(crate) async fn fence(
    connection: &mut PgConnection,
    lease: Lease,
) -> Result<Option<Option<CancelReason>>, sqlx::Error> {
    sqlx::query_scalar!(
        r#"
            SELECT cancel_reason AS "cancel_reason: CancelReason"
            FROM runs
            WHERE id = $1 AND attempt = $2 AND status = 'running'
            FOR SHARE
        "#,
        lease.run_id as RunId,
        lease.attempt
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn steered(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<Vec<TakenRun>, sqlx::Error> {
    let taken = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", input
            FROM runs
            WHERE taken_by = $1
            ORDER BY created_at, id
        "#,
        run_id as RunId
    )
    .fetch_all(connection)
    .await?;

    Ok(taken
        .into_iter()
        .map(|run| TakenRun {
            run_id: run.id.to_string(),
            input: run.input,
        })
        .collect())
}

pub(crate) async fn claim(
    connection: &mut PgConnection,
    graph_ids: &[String],
) -> Result<Option<ClaimedRun>, sqlx::Error> {
    let Some(claimed) = sqlx::query!(
        r#"
            UPDATE runs
            SET status = 'running', attempt = attempt + 1, heartbeat_at = now(),
                started_at = coalesce(started_at, now())
            WHERE id = (
                SELECT id FROM runs
                WHERE status = 'pending' AND graph_id = ANY($1)
                ORDER BY created_at, id
                LIMIT 1
                FOR NO KEY UPDATE SKIP LOCKED
            )
            RETURNING id AS "id: RunId", thread_id AS "thread_id: ThreadId", attempt, input
        "#,
        graph_ids
    )
    .fetch_optional(&mut *connection)
    .await?
    else {
        return Ok(None);
    };

    signals::notify(connection, Channel::Events, &claimed.id.to_string()).await?;

    Ok(Some(ClaimedRun {
        lease: Lease {
            run_id: claimed.id,
            attempt: claimed.attempt,
        },
        thread_id: claimed.thread_id,
        input: claimed.input,
    }))
}

pub(crate) async fn lock_queued_steers(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Vec<QueuedSteer>, sqlx::Error> {
    sqlx::query_as!(
        QueuedSteer,
        r#"
            SELECT id AS "id: RunId", graph_id, input
            FROM runs
            WHERE id IN (
                SELECT id FROM runs
                WHERE thread_id = $1 AND status = 'queued' AND multitask_strategy = 'steer'
                ORDER BY id
                FOR NO KEY UPDATE
            )
            ORDER BY created_at, id
        "#,
        thread_id as ThreadId
    )
    .fetch_all(connection)
    .await
}

pub(crate) async fn lock_held(
    connection: &mut PgConnection,
    lease: Lease,
    dead_after: Duration,
) -> Result<Option<RunningRun>, sqlx::Error> {
    let held = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus", yields, attempt, drains,
                cancel_reason AS "cancel_reason: CancelReason",
                heartbeat_at < now() - make_interval(secs => $3) AS "expired!"
            FROM runs
            WHERE id = $1 AND attempt = $2 AND status = 'running'
            FOR NO KEY UPDATE
        "#,
        lease.run_id as RunId,
        lease.attempt,
        dead_after.as_secs_f64()
    )
    .fetch_optional(connection)
    .await?;

    Ok(held.map(|held| RunningRun {
        run: LockedRun {
            id: held.id,
            thread_id: held.thread_id,
            graph_id: held.graph_id,
            status: held.status,
            yields: held.yields,
        },
        attempt: held.attempt,
        drains: held.drains,
        cancel_reason: held.cancel_reason,
        expired: held.expired,
    }))
}

pub(crate) async fn hand_back(
    connection: &mut PgConnection,
    run: &LockedRun,
    drain: bool,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE runs SET status = 'pending', heartbeat_at = NULL, drains = drains + $2 WHERE id = $1",
        run.id as RunId,
        i32::from(drain)
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Pending, &run.graph_id).await?;
    signals::notify(connection, Channel::Events, &run.id.to_string()).await
}

pub(crate) async fn renew(
    pool: &PgPool,
    leases: &[Lease],
) -> Result<HashMap<RunId, Option<CancelReason>>, sqlx::Error> {
    let run_ids: Vec<RunId> = leases.iter().map(|lease| lease.run_id).collect();
    let attempts: Vec<i32> = leases.iter().map(|lease| lease.attempt).collect();

    let renewed = sqlx::query!(
        r#"
            UPDATE runs
            SET heartbeat_at = now()
            WHERE id IN (
                SELECT r.id
                FROM runs r
                JOIN unnest($1::uuid[], $2::int4[]) AS l (id, attempt)
                    ON l.id = r.id AND l.attempt = r.attempt
                WHERE r.status = 'running'
                ORDER BY r.id
                FOR NO KEY UPDATE OF r
            )
            RETURNING id AS "id: RunId", cancel_reason AS "cancel_reason: CancelReason"
        "#,
        &run_ids as &[RunId],
        &attempts
    )
    .fetch_all(pool)
    .await?;

    Ok(renewed
        .into_iter()
        .map(|run| (run.id, run.cancel_reason))
        .collect())
}

pub(crate) async fn cancel_state(
    pool: &PgPool,
    run_id: RunId,
) -> Result<Option<CancelState>, sqlx::Error> {
    sqlx::query_as!(
        CancelState,
        r#"
            SELECT attempt, status AS "status: RunStatus",
                cancel_reason AS "cancel_reason: CancelReason"
            FROM runs
            WHERE id = $1
        "#,
        run_id as RunId
    )
    .fetch_optional(pool)
    .await
}

pub(crate) async fn expired(
    pool: &PgPool,
    dead_after: Duration,
) -> Result<Vec<Lease>, sqlx::Error> {
    let expired = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", attempt
            FROM runs
            WHERE status = 'running' AND heartbeat_at < now() - make_interval(secs => $1)
        "#,
        dead_after.as_secs_f64()
    )
    .fetch_all(pool)
    .await?;

    Ok(expired
        .into_iter()
        .map(|run| Lease {
            run_id: run.id,
            attempt: run.attempt,
        })
        .collect())
}

pub(crate) async fn pull_ended_runs(
    pool: &PgPool,
    graph_ids: &[String],
    limit: i64,
    ack_deadline: Duration,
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
        ack_deadline.as_secs_f64()
    )
    .fetch_all(pool)
    .await
}

pub(crate) async fn clear_end_due(
    connection: &mut PgConnection,
    run_ids: &[RunId],
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE runs SET end_due_at = NULL WHERE id = ANY($1) AND end_due_at IS NOT NULL",
        run_ids as &[RunId]
    )
    .execute(connection)
    .await?;

    Ok(())
}
