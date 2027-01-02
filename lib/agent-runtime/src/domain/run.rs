use std::{fmt, str::FromStr};

use time::OffsetDateTime;
use uuid::Uuid;

use super::{ThreadId, ThreadStatus};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct RunId(Uuid);

impl From<Uuid> for RunId {
    fn from(id: Uuid) -> Self {
        Self(id)
    }
}

impl From<RunId> for Uuid {
    fn from(id: RunId) -> Self {
        id.0
    }
}

impl FromStr for RunId {
    type Err = uuid::Error;

    fn from_str(text: &str) -> Result<Self, Self::Err> {
        Uuid::parse_str(text).map(Self)
    }
}

impl fmt::Display for RunId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RunStatus {
    Queued,
    Pending,
    Running,
    Success,
    Error,
    Interrupted,
    Cancelled,
}

impl RunStatus {
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Queued => "queued",
            Self::Pending => "pending",
            Self::Running => "running",
            Self::Success => "success",
            Self::Error => "error",
            Self::Interrupted => "interrupted",
            Self::Cancelled => "cancelled",
        }
    }

    #[must_use]
    pub fn is_active(self) -> bool {
        matches!(self, Self::Pending | Self::Running)
    }

    #[must_use]
    pub fn is_ended(self) -> bool {
        matches!(
            self,
            Self::Success | Self::Error | Self::Interrupted | Self::Cancelled
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MultitaskStrategy {
    Reject,
    Enqueue,
    Steer,
    Interrupt,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CancelReason {
    Requested,
    Superseded,
    Taken,
}

#[derive(Debug, Clone)]
pub struct Run {
    pub id: RunId,
    pub thread_id: ThreadId,
    pub graph_id: String,
    pub status: RunStatus,
    pub multitask_strategy: MultitaskStrategy,
    pub yields: bool,
    pub attempt: i32,
    pub drains: i32,
    pub cancel_reason: Option<CancelReason>,
    pub error_code: Option<String>,
    pub error: Option<String>,
    pub result: Option<Vec<u8>>,
    pub taken_by: Option<RunId>,
    pub traceparent: Option<String>,
    pub created_at: OffsetDateTime,
    pub started_at: Option<OffsetDateTime>,
    pub ended_at: Option<OffsetDateTime>,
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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum NewRunPlacement {
    Start,
    Queue { supersede: bool },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Refusal {
    Changed,
    NotIdle,
    NotFound,
}

pub(crate) fn decide_new_run(
    thread_status: ThreadStatus,
    thread_interrupted_by: Option<RunId>,
    active_yields: Option<bool>,
    multitask_strategy: MultitaskStrategy,
    yields: bool,
    interrupted_by: Option<RunId>,
) -> Result<NewRunPlacement, Refusal> {
    let reject = multitask_strategy == MultitaskStrategy::Reject;

    match (thread_status, interrupted_by) {
        (ThreadStatus::Interrupted, Some(answered)) if thread_interrupted_by == Some(answered) => {
            Ok(NewRunPlacement::Start)
        }
        (_, Some(_)) => Err(Refusal::Changed),
        (ThreadStatus::Idle, None) => Ok(NewRunPlacement::Start),
        (ThreadStatus::Interrupted, None) if !yields => Ok(NewRunPlacement::Start),
        (ThreadStatus::Interrupted | ThreadStatus::Busy, None) if reject => Err(Refusal::NotIdle),
        (ThreadStatus::Interrupted, None) => Ok(NewRunPlacement::Queue { supersede: false }),
        (ThreadStatus::Busy, None) => Ok(NewRunPlacement::Queue {
            supersede: multitask_strategy == MultitaskStrategy::Interrupt
                || (!yields && active_yields == Some(true)),
        }),
        (ThreadStatus::Deleted, None) => Err(Refusal::NotFound),
    }
}

#[cfg(test)]
mod tests {
    use uuid::Uuid;

    use super::{MultitaskStrategy, NewRunPlacement, Refusal, RunId, ThreadStatus, decide_new_run};

    fn run_id(n: u128) -> RunId {
        Uuid::from_u128(n).into()
    }

    struct Thread {
        status: ThreadStatus,
        interrupted_by: Option<RunId>,
    }

    fn thread(status: ThreadStatus, interrupted_by: Option<RunId>) -> Thread {
        Thread {
            status,
            interrupted_by,
        }
    }

    #[derive(Debug)]
    struct NewRun {
        multitask_strategy: MultitaskStrategy,
        yields: bool,
        interrupted_by: Option<RunId>,
    }

    fn new_run(
        multitask_strategy: MultitaskStrategy,
        yields: bool,
        interrupted_by: Option<RunId>,
    ) -> NewRun {
        NewRun {
            multitask_strategy,
            yields,
            interrupted_by,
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

    fn placed(thread: &Thread, active_yields: Option<bool>, run: &NewRun) -> Placed {
        match decide_new_run(
            thread.status,
            thread.interrupted_by,
            active_yields,
            run.multitask_strategy,
            run.yields,
            run.interrupted_by,
        ) {
            Ok(NewRunPlacement::Start) => Placed::Start,
            Ok(NewRunPlacement::Queue { supersede: false }) => Placed::Queue,
            Ok(NewRunPlacement::Queue { supersede: true }) => Placed::QueueAndSupersede,
            Err(Refusal::Changed) => Placed::Changed,
            Err(Refusal::NotIdle) => Placed::NotIdle,
            Err(refusal) => panic!("{refusal:?}"),
        }
    }

    #[test]
    fn an_idle_thread_starts_any_new_run() {
        let idle = thread(ThreadStatus::Idle, None);

        for (strategy, yields) in [
            (MultitaskStrategy::Reject, false),
            (MultitaskStrategy::Enqueue, true),
            (MultitaskStrategy::Steer, false),
            (MultitaskStrategy::Interrupt, false),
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
                new_run(MultitaskStrategy::Interrupt, false, None),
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
            assert_eq!(placed(&busy, Some(yielding), &run), want, "{run:?}");
        }
    }
}
