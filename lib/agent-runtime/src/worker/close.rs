use std::time::Duration;

use sqlx::{PgConnection, PgPool};

use crate::{
    config::Leases,
    domain::{CancelReason, Lease, Run, RunId, RunStatus, ThreadId},
    proto::Event,
    runs::{Ending, LockedRun, end, find, lock_thread, step_aside},
    signals::{self, Channel},
};

use super::{error::WorkerError, writes::insert_events};

pub(crate) const ATTEMPTS_EXHAUSTED: &str = "attempts_exhausted";
pub(crate) const DRAINS_EXHAUSTED: &str = "drains_exhausted";

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Closing {
    Finish(Ending),
    Requeue,
    Retry,
    Abandon,
    Expire,
    Recover,
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum Outcome {
    End(Ending),
    StepAside,
    Pending { drain: bool },
}

#[derive(Debug, Clone)]
struct Held {
    run: LockedRun,
    attempt: i32,
    drains: i32,
    cancel_reason: Option<CancelReason>,
    expired: bool,
}

fn failed(error_code: &str, error: String) -> Ending {
    Ending {
        status: RunStatus::Error,
        cancel_reason: None,
        taken_by: None,
        error_code: Some(error_code.to_owned()),
        error: Some(error),
        result: None,
    }
}

fn outcome(held: &Held, closing: Closing, leases: &Leases) -> Result<Option<Outcome>, WorkerError> {
    let stop = |ending: Ending| {
        if held.run.yields && held.cancel_reason == Some(CancelReason::Superseded) {
            Outcome::StepAside
        } else {
            Outcome::End(ending)
        }
    };

    let outcome = match (closing, held.cancel_reason) {
        (Closing::Expire, _) if !held.expired => return Ok(None),
        (Closing::Finish(ending), None) if ending.status == RunStatus::Cancelled => {
            return Err(WorkerError::InvalidFrame(
                "a run finishes cancelled only after the runtime sent Cancel".to_owned(),
            ));
        }
        (Closing::Finish(ending), Some(_)) if ending.status == RunStatus::Cancelled => stop(ending),
        (Closing::Finish(ending), _) => Outcome::End(ending),
        (_, Some(reason)) => stop(Ending::cancelled(reason)),
        (Closing::Requeue, None) if held.drains >= leases.max_drains => Outcome::End(failed(
            DRAINS_EXHAUSTED,
            format!("the run was handed back {} times", leases.max_drains),
        )),
        (Closing::Requeue | Closing::Recover, None) => Outcome::Pending { drain: true },
        (Closing::Abandon | Closing::Expire, None)
            if held.attempt - held.drains >= leases.max_attempts =>
        {
            Outcome::End(failed(
                ATTEMPTS_EXHAUSTED,
                format!("the run's lease was lost {} times", leases.max_attempts),
            ))
        }
        (Closing::Retry, None) if held.attempt - held.drains >= leases.max_attempts => {
            Outcome::End(failed(
                ATTEMPTS_EXHAUSTED,
                format!("the run failed {} times", leases.max_attempts),
            ))
        }
        (Closing::Abandon | Closing::Expire | Closing::Retry, None) => {
            Outcome::Pending { drain: false }
        }
    };

    Ok(Some(outcome))
}

async fn lock_held(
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

async fn hand_back(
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

pub(crate) async fn close_lease(
    pool: &PgPool,
    lease: Lease,
    closing: Closing,
    events: &[Event],
    leases: &Leases,
) -> Result<Option<Run>, WorkerError> {
    let mut transaction = pool.begin().await?;

    let Some(thread_id) = sqlx::query_scalar!(
        r#"SELECT thread_id AS "thread_id: ThreadId" FROM runs WHERE id = $1"#,
        lease.run_id as RunId
    )
    .fetch_optional(&mut *transaction)
    .await?
    else {
        return Ok(None);
    };

    lock_thread(&mut transaction, thread_id).await?;

    let Some(held) = lock_held(&mut transaction, lease, leases.dead_after).await? else {
        return Ok(None);
    };

    let Some(outcome) = outcome(&held, closing, leases)? else {
        return Ok(None);
    };

    insert_events(&mut transaction, lease, events).await?;

    match outcome {
        Outcome::End(ending) => end(&mut transaction, &held.run, ending).await?,
        Outcome::StepAside => step_aside(&mut transaction, &held.run).await?,
        Outcome::Pending { drain } => hand_back(&mut transaction, &held.run, drain).await?,
    }

    let run = find(&mut transaction, lease.run_id).await?;

    transaction.commit().await?;

    Ok(run)
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use uuid::Uuid;

    use crate::{
        config::Leases,
        domain::{CancelReason, RunStatus},
        runs::{Ending, LockedRun},
        worker::error::WorkerError,
    };

    use super::{ATTEMPTS_EXHAUSTED, Closing, DRAINS_EXHAUSTED, Held, Outcome, failed, outcome};

    fn leases() -> Leases {
        Leases {
            heartbeat: Duration::from_secs(10),
            dead_after: Duration::from_secs(30),
            sweep_interval: Duration::from_secs(15),
            max_attempts: 3,
            max_drains: 2,
            cancel_grace: Duration::from_secs(30),
        }
    }

    fn held(yields: bool, attempt: i32, drains: i32, cancel_reason: Option<CancelReason>) -> Held {
        Held {
            run: LockedRun {
                id: Uuid::from_u128(1).to_string().parse().unwrap(),
                thread_id: Uuid::from_u128(2).to_string().parse().unwrap(),
                graph_id: "agent".to_owned(),
                status: RunStatus::Running,
                yields,
            },
            attempt,
            drains,
            cancel_reason,
            expired: true,
        }
    }

    fn finished(status: RunStatus) -> Ending {
        Ending {
            status,
            cancel_reason: None,
            taken_by: None,
            error_code: None,
            error: None,
            result: Some(b"done".to_vec()),
        }
    }

    fn decide(held: &Held, closing: Closing) -> Option<Outcome> {
        outcome(held, closing, &leases()).unwrap()
    }

    #[test]
    fn a_finish_ends_the_run_as_the_worker_says_even_after_a_cancel() {
        for (status, cancel_reason) in [
            (RunStatus::Success, None),
            (RunStatus::Error, None),
            (RunStatus::Interrupted, None),
            (RunStatus::Success, Some(CancelReason::Requested)),
            (RunStatus::Cancelled, Some(CancelReason::Requested)),
            (RunStatus::Cancelled, Some(CancelReason::Superseded)),
        ] {
            assert_eq!(
                decide(
                    &held(false, 1, 0, cancel_reason),
                    Closing::Finish(finished(status))
                ),
                Some(Outcome::End(finished(status))),
                "{status:?} after {cancel_reason:?}"
            );
        }
    }

    #[test]
    fn a_finish_cancelled_needs_a_cancel_first() {
        let refused = outcome(
            &held(false, 1, 0, None),
            Closing::Finish(finished(RunStatus::Cancelled)),
            &leases(),
        );

        assert!(matches!(refused, Err(WorkerError::InvalidFrame(_))));
    }

    #[test]
    fn a_superseded_run_that_yields_steps_aside_however_its_lease_closes() {
        let superseded = held(true, 1, 0, Some(CancelReason::Superseded));

        for closing in [
            Closing::Finish(finished(RunStatus::Cancelled)),
            Closing::Requeue,
            Closing::Retry,
            Closing::Abandon,
            Closing::Expire,
            Closing::Recover,
        ] {
            assert_eq!(
                decide(&superseded, closing.clone()),
                Some(Outcome::StepAside),
                "{closing:?}"
            );
        }
    }

    #[test]
    fn a_cancelled_run_ends_cancelled_however_its_lease_closes() {
        let cancelled = held(true, 1, 0, Some(CancelReason::Requested));

        for closing in [
            Closing::Requeue,
            Closing::Retry,
            Closing::Abandon,
            Closing::Expire,
            Closing::Recover,
        ] {
            assert_eq!(
                decide(&cancelled, closing.clone()),
                Some(Outcome::End(Ending::cancelled(CancelReason::Requested))),
                "{closing:?}"
            );
        }
    }

    #[test]
    fn a_requeue_drains_until_the_drains_run_out() {
        assert_eq!(
            decide(&held(false, 2, 1, None), Closing::Requeue),
            Some(Outcome::Pending { drain: true })
        );
        assert_eq!(
            decide(&held(false, 3, 2, None), Closing::Requeue),
            Some(Outcome::End(failed(
                DRAINS_EXHAUSTED,
                "the run was handed back 2 times".to_owned()
            )))
        );
    }

    #[test]
    fn a_lost_lease_counts_an_attempt_until_the_attempts_run_out() {
        for closing in [Closing::Abandon, Closing::Expire] {
            assert_eq!(
                decide(&held(false, 3, 1, None), closing.clone()),
                Some(Outcome::Pending { drain: false }),
                "{closing:?}"
            );
            assert_eq!(
                decide(&held(false, 4, 1, None), closing.clone()),
                Some(Outcome::End(failed(
                    ATTEMPTS_EXHAUSTED,
                    "the run's lease was lost 3 times".to_owned()
                ))),
                "{closing:?}"
            );
        }
    }

    #[test]
    fn a_retry_counts_an_attempt_until_the_attempts_run_out() {
        assert_eq!(
            decide(&held(false, 3, 1, None), Closing::Retry),
            Some(Outcome::Pending { drain: false })
        );
        assert_eq!(
            decide(&held(false, 4, 1, None), Closing::Retry),
            Some(Outcome::End(failed(
                ATTEMPTS_EXHAUSTED,
                "the run failed 3 times".to_owned()
            )))
        );
    }

    #[test]
    fn a_recovered_lease_is_a_drain() {
        assert_eq!(
            decide(&held(false, 9, 1, None), Closing::Recover),
            Some(Outcome::Pending { drain: true })
        );
    }

    #[test]
    fn the_sweep_leaves_a_lease_that_was_renewed() {
        let renewed = Held {
            expired: false,
            ..held(false, 1, 0, Some(CancelReason::Requested))
        };

        assert_eq!(decide(&renewed, Closing::Expire), None);
    }
}
