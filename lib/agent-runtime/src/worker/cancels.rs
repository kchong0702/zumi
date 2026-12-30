use tokio::sync::broadcast::error::RecvError;
use tracing::warn;

use crate::{
    domain::{CancelReason, Lease, RunId, RunStatus},
    signals::{Channel, Signal},
};

use super::{WorkerService, registry::Control};

fn control(
    lease: Lease,
    attempt: i32,
    status: RunStatus,
    cancel_reason: Option<CancelReason>,
) -> Option<Control> {
    if attempt < lease.attempt {
        return None;
    }

    if attempt == lease.attempt && status == RunStatus::Running {
        return cancel_reason.map(Control::Cancel);
    }

    Some(Control::Lost)
}

async fn check(worker: &WorkerService, lease: Lease) -> Result<Option<Control>, sqlx::Error> {
    let run = sqlx::query!(
        r#"
            SELECT attempt, status AS "status: RunStatus",
                cancel_reason AS "cancel_reason: CancelReason"
            FROM runs
            WHERE id = $1
        "#,
        lease.run_id as RunId
    )
    .fetch_optional(&worker.pool)
    .await?;

    Ok(match run {
        Some(run) => control(lease, run.attempt, run.status, run.cancel_reason),
        None => Some(Control::Lost),
    })
}

pub(crate) async fn listen_for_cancels(worker: WorkerService) {
    let mut receiver = worker.signals.subscribe();

    loop {
        let signal = tokio::select! {
            () = worker.stopping.cancelled() => return,
            signal = receiver.recv() => signal,
        };

        let run_id = match signal {
            Ok(Signal::Notified {
                channel: Channel::Cancels,
                payload,
            }) => payload,
            Ok(_) | Err(RecvError::Lagged(_)) => continue,
            Err(RecvError::Closed) => return,
        };

        let Some(lease) = run_id
            .parse()
            .ok()
            .and_then(|run_id| worker.registry.lease(run_id))
        else {
            continue;
        };

        match check(&worker, lease).await {
            Ok(Some(control)) => worker.registry.send(lease, control),
            Ok(None) => {}
            Err(error) => warn!(%error, run_id = %lease.run_id, "failed to read a cancelled run"),
        }
    }
}

#[cfg(test)]
mod tests {
    use uuid::Uuid;

    use super::{CancelReason, Control, Lease, RunStatus, control};

    #[test]
    fn a_cancel_notice_is_read_against_the_attempt_held() {
        let lease = Lease {
            run_id: Uuid::from_u128(1).to_string().parse().unwrap(),
            attempt: 2,
        };

        for (attempt, status, cancel_reason, want) in [
            (1, RunStatus::Pending, None, None),
            (2, RunStatus::Running, None, None),
            (
                2,
                RunStatus::Running,
                Some(CancelReason::Superseded),
                Some(Control::Cancel(CancelReason::Superseded)),
            ),
            (
                2,
                RunStatus::Cancelled,
                Some(CancelReason::Requested),
                Some(Control::Lost),
            ),
            (3, RunStatus::Running, None, Some(Control::Lost)),
        ] {
            assert_eq!(
                control(lease, attempt, status, cancel_reason),
                want,
                "{attempt} {status:?} {cancel_reason:?}"
            );
        }
    }
}
