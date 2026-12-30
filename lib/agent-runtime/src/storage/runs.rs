use std::{collections::HashMap, time::Duration};

use sqlx::{PgConnection, PgPool};
use time::OffsetDateTime;
use tokio::sync::mpsc::UnboundedReceiver;
use tokio_util::sync::CancellationToken;

use crate::{
    models::{
        CancelReason, Lease, MultitaskStrategy, Run, RunId, RunStatus, ThreadId, ThreadStatus,
    },
    proto::{Event, TakenRun, lease_response::Leased},
    signals::{self, Channel},
    worker::{Control, Leases},
};

use super::{
    StorageError, checkpoints, events,
    threads::{LockedThread, ensure_thread, lock_thread, purge, set_thread},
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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Placement {
    Start,
    Queue { supersede: bool },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Ending {
    pub status: RunStatus,
    pub cancel_reason: Option<CancelReason>,
    pub taken_by: Option<RunId>,
    pub error_code: Option<String>,
    pub error: Option<String>,
    pub result: Option<Vec<u8>>,
}

impl Ending {
    pub(crate) fn cancelled(reason: CancelReason) -> Self {
        Self {
            status: RunStatus::Cancelled,
            cancel_reason: Some(reason),
            taken_by: None,
            error_code: None,
            error: None,
            result: None,
        }
    }
}

#[derive(Debug, Clone)]
pub(crate) struct Held {
    pub run: LockedRun,
    pub attempt: i32,
    pub drains: i32,
    pub cancel_reason: Option<CancelReason>,
    pub expired: bool,
}

pub(crate) struct Claim {
    pub lease: Lease,
    pub thread_id: ThreadId,
    pub leased: Leased,
    pub control: UnboundedReceiver<Control>,
}

fn place(
    thread: &LockedThread,
    active: Option<&LockedRun>,
    run: &NewRun,
) -> Result<Placement, StorageError> {
    let reject = run.multitask_strategy == MultitaskStrategy::Reject;

    match (thread.status, run.interrupted_by) {
        (ThreadStatus::Interrupted, Some(answered)) if thread.interrupted_by == Some(answered) => {
            Ok(Placement::Start)
        }
        (status, Some(_)) => Err(StorageError::ThreadChanged {
            status,
            interrupted_by: thread.interrupted_by,
        }),
        (ThreadStatus::Idle, None) => Ok(Placement::Start),
        (ThreadStatus::Interrupted, None) if !run.yields => Ok(Placement::Start),
        (ThreadStatus::Interrupted | ThreadStatus::Busy, None) if reject => {
            Err(StorageError::ThreadNotIdle {
                status: thread.status,
                active_run_id: active.map(|active| active.id),
            })
        }
        (ThreadStatus::Interrupted, None) => Ok(Placement::Queue { supersede: false }),
        (ThreadStatus::Busy, None) => Ok(Placement::Queue {
            supersede: run.multitask_strategy == MultitaskStrategy::Now
                || (!run.yields && active.is_some_and(|active| active.yields)),
        }),
        (ThreadStatus::Deleted, None) => Err(StorageError::ThreadNotFound),
    }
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

pub(crate) async fn start(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: RunId,
    graph_id: &str,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE runs SET status = 'pending' WHERE id = $1",
        run_id as RunId
    )
    .execute(&mut *connection)
    .await?;

    set_thread(connection, thread_id, ThreadStatus::Busy, None).await?;

    signals::notify(connection, Channel::Pending, graph_id).await?;
    signals::notify(connection, Channel::Events, &run_id.to_string()).await
}

pub(crate) async fn promote(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    paused_by: Option<RunId>,
) -> Result<(), sqlx::Error> {
    let head = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", graph_id,
                multitask_strategy AS "multitask_strategy: MultitaskStrategy"
            FROM runs
            WHERE thread_id = $1 AND status = 'queued'
            ORDER BY multitask_strategy = 'now' DESC, yields, created_at, id
            LIMIT 1
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(&mut *connection)
    .await?;

    match (head, paused_by) {
        (Some(head), None) => start(connection, thread_id, head.id, &head.graph_id).await,
        (Some(head), Some(_)) if head.multitask_strategy == MultitaskStrategy::Now => {
            start(connection, thread_id, head.id, &head.graph_id).await
        }
        (_, Some(paused_by)) => {
            set_thread(
                connection,
                thread_id,
                ThreadStatus::Interrupted,
                Some(paused_by),
            )
            .await
        }
        (None, None) => set_thread(connection, thread_id, ThreadStatus::Idle, None).await,
    }
}

pub(crate) async fn end(
    connection: &mut PgConnection,
    run: &LockedRun,
    ending: Ending,
) -> Result<(), sqlx::Error> {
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
        return Ok(());
    }

    signals::notify(connection, Channel::Ends, &run.graph_id).await?;
    signals::notify(connection, Channel::Events, &run.id.to_string()).await?;

    if run.status.is_active() {
        let paused_by = (ending.status == RunStatus::Interrupted).then_some(run.id);

        promote(connection, run.thread_id, paused_by).await?;
    }

    Ok(())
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

pub(crate) async fn step_aside(
    connection: &mut PgConnection,
    run: &LockedRun,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        r#"
            UPDATE runs
            SET status = 'queued', heartbeat_at = NULL, cancel_reason = NULL,
                drains = drains + CASE WHEN status = 'running' THEN 1 ELSE 0 END
            WHERE id = $1
        "#,
        run.id as RunId
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Events, &run.id.to_string()).await?;

    promote(connection, run.thread_id, None).await
}

pub(crate) async fn supersede(
    connection: &mut PgConnection,
    active: &LockedRun,
) -> Result<(), sqlx::Error> {
    match active.status {
        RunStatus::Pending if active.yields => step_aside(connection, active).await,
        RunStatus::Pending => {
            end(
                connection,
                active,
                Ending::cancelled(CancelReason::Superseded),
            )
            .await
        }
        _ => request_stop(connection, active.id, CancelReason::Superseded).await,
    }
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

async fn insert(connection: &mut PgConnection, run: &NewRun) -> Result<bool, sqlx::Error> {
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

async fn lock_existing(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<(LockedThread, LockedRun), StorageError> {
    let thread_id = thread_id_of(&mut *connection, run_id)
        .await?
        .ok_or(StorageError::RunNotFound)?;

    let thread = lock_thread(connection, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(StorageError::RunNotFound)?;

    let run = lock_run(connection, run_id)
        .await?
        .ok_or(StorageError::RunNotFound)?;

    Ok((thread, run))
}

async fn read(connection: &mut PgConnection, run_id: RunId) -> Result<Run, StorageError> {
    find(connection, run_id)
        .await?
        .ok_or(StorageError::RunNotFound)
}

pub(crate) async fn create(pool: &PgPool, run: NewRun) -> Result<(Run, bool), StorageError> {
    let mut transaction = pool.begin().await?;

    ensure_thread(&mut transaction, run.thread_id).await?;

    let thread = lock_thread(&mut transaction, run.thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(StorageError::ThreadNotFound)?;

    if let Some(existing) = find(&mut transaction, run.id).await? {
        if existing.thread_id != run.thread_id {
            return Err(StorageError::RunOnOtherThread);
        }

        return Ok((existing, false));
    }

    let active = lock_active_run(&mut transaction, run.thread_id).await?;
    let placement = place(&thread, active.as_ref(), &run)?;

    if !insert(&mut transaction, &run).await? {
        return Err(StorageError::RunOnOtherThread);
    }

    match (placement, &active) {
        (Placement::Start, _) => {
            start(&mut transaction, run.thread_id, run.id, &run.graph_id).await?;
        }
        (Placement::Queue { supersede: true }, Some(active)) => {
            supersede(&mut transaction, active).await?;
        }
        (Placement::Queue { .. }, _) => {}
    }

    let created = read(&mut transaction, run.id).await?;

    transaction.commit().await?;

    Ok((created, true))
}

pub(crate) async fn update(
    pool: &PgPool,
    run_id: RunId,
    input: Vec<u8>,
) -> Result<Run, StorageError> {
    let mut transaction = pool.begin().await?;

    let (_, run) = lock_existing(&mut transaction, run_id).await?;

    if run.status != RunStatus::Queued {
        return Err(StorageError::RunNotQueued);
    }

    sqlx::query!(
        "UPDATE runs SET input = $2 WHERE id = $1",
        run_id as RunId,
        input
    )
    .execute(&mut *transaction)
    .await?;

    let updated = read(&mut transaction, run_id).await?;

    transaction.commit().await?;

    Ok(updated)
}

pub(crate) async fn send_now(pool: &PgPool, run_id: RunId) -> Result<Run, StorageError> {
    let mut transaction = pool.begin().await?;

    let (thread, run) = lock_existing(&mut transaction, run_id).await?;

    if run.status != RunStatus::Queued {
        return Err(StorageError::RunNotQueued);
    }

    if run.yields {
        return Err(StorageError::YieldsSentNow);
    }

    sqlx::query!(
        "UPDATE runs SET multitask_strategy = 'now' WHERE id = $1",
        run_id as RunId
    )
    .execute(&mut *transaction)
    .await?;

    match thread.status {
        ThreadStatus::Busy => {
            if let Some(active) = lock_active_run(&mut transaction, thread.id).await? {
                supersede(&mut transaction, &active).await?;
            }
        }
        ThreadStatus::Interrupted => {
            start(&mut transaction, thread.id, run.id, &run.graph_id).await?;
        }
        ThreadStatus::Idle | ThreadStatus::Deleted => {}
    }

    let sent = read(&mut transaction, run_id).await?;

    transaction.commit().await?;

    Ok(sent)
}

pub(crate) async fn cancel(
    pool: &PgPool,
    run_id: RunId,
    queued_only: bool,
) -> Result<Run, StorageError> {
    let mut transaction = pool.begin().await?;

    let (_, run) = lock_existing(&mut transaction, run_id).await?;

    if queued_only && run.status != RunStatus::Queued {
        return Err(StorageError::RunNotQueued);
    }

    match run.status {
        RunStatus::Queued | RunStatus::Pending => {
            end(
                &mut transaction,
                &run,
                Ending::cancelled(CancelReason::Requested),
            )
            .await?;
        }
        RunStatus::Running => {
            request_stop(&mut transaction, run.id, CancelReason::Requested).await?;
        }
        RunStatus::Success | RunStatus::Error | RunStatus::Interrupted | RunStatus::Cancelled => {}
    }

    let cancelled = read(&mut transaction, run_id).await?;

    transaction.commit().await?;

    Ok(cancelled)
}

pub(crate) async fn get(
    pool: &PgPool,
    run_id: RunId,
    include_input: bool,
) -> Result<(Run, Option<Vec<u8>>), StorageError> {
    let mut connection = pool.acquire().await?;

    let run = find(&mut connection, run_id)
        .await?
        .ok_or(StorageError::RunNotFound)?;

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
    pool: &PgPool,
    leases: &Leases,
    graph_ids: &[String],
    stopping: &CancellationToken,
) -> Result<Option<Claim>, sqlx::Error> {
    let mut transaction = pool.begin().await?;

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
    .fetch_optional(&mut *transaction)
    .await?
    else {
        return Ok(None);
    };

    if stopping.is_cancelled() {
        return Ok(None);
    }

    let lease = Lease {
        run_id: claimed.id,
        attempt: claimed.attempt,
    };

    let run = find(&mut transaction, lease.run_id)
        .await?
        .ok_or(sqlx::Error::RowNotFound)?;
    let resuming = checkpoints::resuming(&mut transaction, claimed.thread_id, lease.run_id).await?;
    let steered = if lease.attempt > 1 {
        steered(&mut transaction, lease.run_id).await?
    } else {
        Vec::new()
    };

    signals::notify(&mut transaction, Channel::Events, &lease.run_id.to_string()).await?;

    let control = leases.hold(lease);

    if let Err(error) = transaction.commit().await {
        leases.release(lease);
        return Err(error);
    }

    leases.confirm(lease);

    Ok(Some(Claim {
        lease,
        thread_id: claimed.thread_id,
        leased: Leased {
            run: Some(run.into()),
            input: claimed.input,
            resuming,
            steered,
        },
        control,
    }))
}

pub(crate) async fn take_steers(
    pool: &PgPool,
    lease: Lease,
    thread_id: ThreadId,
    events: &[Event],
) -> Result<Option<Vec<TakenRun>>, sqlx::Error> {
    let mut transaction = pool.begin().await?;

    lock_thread(&mut transaction, thread_id).await?;

    let Some(cancel_reason) = fence(&mut transaction, lease).await? else {
        return Ok(None);
    };

    events::insert_events(&mut transaction, lease, events).await?;

    if cancel_reason.is_some() {
        transaction.commit().await?;

        return Ok(Some(Vec::new()));
    }

    let steers = sqlx::query!(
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
    .fetch_all(&mut *transaction)
    .await?;

    let mut taken = Vec::with_capacity(steers.len());

    for steer in steers {
        let run = LockedRun {
            id: steer.id,
            thread_id,
            graph_id: steer.graph_id,
            status: RunStatus::Queued,
            yields: false,
        };

        end(
            &mut transaction,
            &run,
            Ending {
                taken_by: Some(lease.run_id),
                ..Ending::cancelled(CancelReason::Taken)
            },
        )
        .await?;

        taken.push(TakenRun {
            run_id: steer.id.to_string(),
            input: steer.input,
        });
    }

    transaction.commit().await?;

    Ok(Some(taken))
}

pub(crate) async fn lock_held(
    connection: &mut PgConnection,
    lease: Lease,
    dead_after: Duration,
) -> Result<Option<Held>, sqlx::Error> {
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

    Ok(held.map(|held| Held {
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
) -> Result<Option<(i32, RunStatus, Option<CancelReason>)>, sqlx::Error> {
    let run = sqlx::query!(
        r#"
            SELECT attempt, status AS "status: RunStatus",
                cancel_reason AS "cancel_reason: CancelReason"
            FROM runs
            WHERE id = $1
        "#,
        run_id as RunId
    )
    .fetch_optional(pool)
    .await?;

    Ok(run.map(|run| (run.attempt, run.status, run.cancel_reason)))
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

pub(crate) async fn pull_ended(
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

pub(crate) async fn acknowledge_ended(
    pool: &PgPool,
    run_ids: &[RunId],
) -> Result<(), StorageError> {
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

#[cfg(test)]
mod tests {
    use uuid::Uuid;

    use super::{
        LockedRun, LockedThread, MultitaskStrategy, NewRun, Placement, RunId, RunStatus,
        StorageError, ThreadId, ThreadStatus, place,
    };

    fn run_id(n: u128) -> RunId {
        Uuid::from_u128(n).to_string().parse().unwrap()
    }

    fn thread(status: ThreadStatus, interrupted_by: Option<RunId>) -> LockedThread {
        LockedThread {
            id: Uuid::from_u128(100)
                .to_string()
                .parse::<ThreadId>()
                .unwrap(),
            status,
            interrupted_by,
        }
    }

    fn active(yields: bool) -> LockedRun {
        LockedRun {
            id: run_id(1),
            thread_id: thread(ThreadStatus::Busy, None).id,
            graph_id: "agent".to_owned(),
            status: RunStatus::Running,
            yields,
        }
    }

    fn new_run(
        multitask_strategy: MultitaskStrategy,
        yields: bool,
        interrupted_by: Option<RunId>,
    ) -> NewRun {
        NewRun {
            id: run_id(2),
            thread_id: thread(ThreadStatus::Idle, None).id,
            graph_id: "agent".to_owned(),
            input: Vec::new(),
            multitask_strategy,
            yields,
            interrupted_by,
            traceparent: None,
        }
    }

    #[derive(Debug, PartialEq, Eq)]
    enum Placed {
        Start,
        Queue,
        QueueAndSupersede,
        Changed,
        NotIdle,
    }

    fn placed(thread: &LockedThread, active: Option<&LockedRun>, run: &NewRun) -> Placed {
        match place(thread, active, run) {
            Ok(Placement::Start) => Placed::Start,
            Ok(Placement::Queue { supersede: false }) => Placed::Queue,
            Ok(Placement::Queue { supersede: true }) => Placed::QueueAndSupersede,
            Err(StorageError::ThreadChanged { .. }) => Placed::Changed,
            Err(StorageError::ThreadNotIdle { .. }) => Placed::NotIdle,
            Err(error) => panic!("{error}"),
        }
    }

    #[test]
    fn an_idle_thread_starts_any_new_run() {
        let idle = thread(ThreadStatus::Idle, None);

        for (strategy, yields) in [
            (MultitaskStrategy::Reject, false),
            (MultitaskStrategy::Enqueue, true),
            (MultitaskStrategy::Steer, false),
            (MultitaskStrategy::Now, false),
        ] {
            assert_eq!(
                placed(&idle, None, &new_run(strategy, yields, None)),
                Placed::Start
            );
        }
    }

    #[test]
    fn a_paused_thread_starts_answers_and_peoples_runs_and_holds_runs_that_yield() {
        let paused = thread(ThreadStatus::Interrupted, Some(run_id(1)));

        for (run, want) in [
            (
                new_run(MultitaskStrategy::Enqueue, false, Some(run_id(1))),
                Placed::Start,
            ),
            (
                new_run(MultitaskStrategy::Enqueue, false, Some(run_id(9))),
                Placed::Changed,
            ),
            (
                new_run(MultitaskStrategy::Reject, false, None),
                Placed::Start,
            ),
            (
                new_run(MultitaskStrategy::Enqueue, true, None),
                Placed::Queue,
            ),
            (
                new_run(MultitaskStrategy::Reject, true, None),
                Placed::NotIdle,
            ),
        ] {
            assert_eq!(placed(&paused, None, &run), want, "{run:?}");
        }
    }

    #[test]
    fn a_busy_thread_queues_new_runs_and_supersedes_for_now_and_for_people() {
        let busy = thread(ThreadStatus::Busy, None);

        for (yielding, run, want) in [
            (
                false,
                new_run(MultitaskStrategy::Enqueue, false, Some(run_id(1))),
                Placed::Changed,
            ),
            (
                false,
                new_run(MultitaskStrategy::Reject, false, None),
                Placed::NotIdle,
            ),
            (
                true,
                new_run(MultitaskStrategy::Reject, false, None),
                Placed::NotIdle,
            ),
            (
                false,
                new_run(MultitaskStrategy::Enqueue, false, None),
                Placed::Queue,
            ),
            (
                false,
                new_run(MultitaskStrategy::Steer, false, None),
                Placed::Queue,
            ),
            (
                false,
                new_run(MultitaskStrategy::Now, false, None),
                Placed::QueueAndSupersede,
            ),
            (
                true,
                new_run(MultitaskStrategy::Enqueue, false, None),
                Placed::QueueAndSupersede,
            ),
            (
                true,
                new_run(MultitaskStrategy::Enqueue, true, None),
                Placed::Queue,
            ),
        ] {
            assert_eq!(
                placed(&busy, Some(&active(yielding)), &run),
                want,
                "{run:?}"
            );
        }
    }
}
