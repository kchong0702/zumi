use sqlx::{PgConnection, PgPool};

use crate::domain::{
    CancelReason, MultitaskStrategy, Run, RunId, RunStatus, ThreadId, ThreadStatus,
};

use super::{
    end::{Ending, end},
    error::RunsError,
    list::find,
    queue::{
        LockedRun, LockedThread, ensure_thread, lock_active_run, lock_run, lock_thread,
        request_stop, start, supersede,
    },
};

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

fn place(
    thread: &LockedThread,
    active: Option<&LockedRun>,
    run: &NewRun,
) -> Result<Placement, RunsError> {
    let reject = run.multitask_strategy == MultitaskStrategy::Reject;

    match (thread.status, run.interrupted_by) {
        (ThreadStatus::Interrupted, Some(answered)) if thread.interrupted_by == Some(answered) => {
            Ok(Placement::Start)
        }
        (status, Some(_)) => Err(RunsError::ThreadChanged {
            status,
            interrupted_by: thread.interrupted_by,
        }),
        (ThreadStatus::Idle, None) => Ok(Placement::Start),
        (ThreadStatus::Interrupted, None) if !run.yields => Ok(Placement::Start),
        (ThreadStatus::Interrupted | ThreadStatus::Busy, None) if reject => {
            Err(RunsError::ThreadNotIdle {
                status: thread.status,
                active_run_id: active.map(|active| active.id),
            })
        }
        (ThreadStatus::Interrupted, None) => Ok(Placement::Queue { supersede: false }),
        (ThreadStatus::Busy, None) => Ok(Placement::Queue {
            supersede: run.multitask_strategy == MultitaskStrategy::Now
                || (!run.yields && active.is_some_and(|active| active.yields)),
        }),
        (ThreadStatus::Deleted, None) => Err(RunsError::ThreadNotFound),
    }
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
) -> Result<(LockedThread, LockedRun), RunsError> {
    let thread_id = sqlx::query_scalar!(
        r#"SELECT thread_id AS "thread_id: ThreadId" FROM runs WHERE id = $1"#,
        run_id as RunId
    )
    .fetch_optional(&mut *connection)
    .await?
    .ok_or(RunsError::RunNotFound)?;

    let thread = lock_thread(connection, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(RunsError::RunNotFound)?;

    let run = lock_run(connection, run_id)
        .await?
        .ok_or(RunsError::RunNotFound)?;

    Ok((thread, run))
}

async fn read(connection: &mut PgConnection, run_id: RunId) -> Result<Run, RunsError> {
    find(connection, run_id)
        .await?
        .ok_or(RunsError::RunNotFound)
}

pub(crate) async fn create(pool: &PgPool, run: NewRun) -> Result<(Run, bool), RunsError> {
    let mut transaction = pool.begin().await?;

    ensure_thread(&mut transaction, run.thread_id).await?;

    let thread = lock_thread(&mut transaction, run.thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(RunsError::ThreadNotFound)?;

    if let Some(existing) = find(&mut transaction, run.id).await? {
        if existing.thread_id != run.thread_id {
            return Err(RunsError::RunOnOtherThread);
        }

        return Ok((existing, false));
    }

    let active = lock_active_run(&mut transaction, run.thread_id).await?;
    let placement = place(&thread, active.as_ref(), &run)?;

    if !insert(&mut transaction, &run).await? {
        return Err(RunsError::RunOnOtherThread);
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

pub(crate) async fn update(pool: &PgPool, run_id: RunId, input: Vec<u8>) -> Result<Run, RunsError> {
    let mut transaction = pool.begin().await?;

    let (_, run) = lock_existing(&mut transaction, run_id).await?;

    if run.status != RunStatus::Queued {
        return Err(RunsError::RunNotQueued);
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

pub(crate) async fn send_now(pool: &PgPool, run_id: RunId) -> Result<Run, RunsError> {
    let mut transaction = pool.begin().await?;

    let (thread, run) = lock_existing(&mut transaction, run_id).await?;

    if run.status != RunStatus::Queued {
        return Err(RunsError::RunNotQueued);
    }

    if run.yields {
        return Err(RunsError::YieldsSentNow);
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
) -> Result<Run, RunsError> {
    let mut transaction = pool.begin().await?;

    let (_, run) = lock_existing(&mut transaction, run_id).await?;

    if queued_only && run.status != RunStatus::Queued {
        return Err(RunsError::RunNotQueued);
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

#[cfg(test)]
mod tests {
    use uuid::Uuid;

    use super::{
        LockedRun, LockedThread, MultitaskStrategy, NewRun, Placement, RunId, RunStatus, RunsError,
        ThreadId, ThreadStatus, place,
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
            Err(RunsError::ThreadChanged { .. }) => Placed::Changed,
            Err(RunsError::ThreadNotIdle { .. }) => Placed::NotIdle,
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
