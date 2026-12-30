use tokio::{
    sync::mpsc::{Sender, UnboundedReceiver},
    time::{Instant, sleep, sleep_until},
};
use tonic::{Status, Streaming};
use tracing::{error, warn};

use crate::{
    domain::{Lease, RunStatus, ThreadId},
    proto::{
        self, Event, LeaseRequest, LeaseResponse,
        lease_request::{self, Finish},
        lease_response::{self, Cancel, Done, Lost, Saved, Steers, Stopped},
    },
    runs::Ending,
    signals::{self, Channel},
};

use super::{
    WorkerService,
    claim::{Claim, claim},
    close::{ATTEMPTS_EXHAUSTED, Closing, DRAINS_EXHAUSTED, close_lease},
    error::WorkerError,
    registry::Control,
    steers::take_steers,
    writes::{Batch, Save, save},
};

type Outbound = Sender<Result<LeaseResponse, Status>>;

enum Held {
    Done,
    Lost,
    Abandoned,
}

async fn send(outbound: &Outbound, frame: lease_response::Frame) -> bool {
    outbound
        .send(Ok(LeaseResponse { frame: Some(frame) }))
        .await
        .is_ok()
}

async fn refuse(outbound: &Outbound, message: &str) {
    outbound
        .send(Err(Status::invalid_argument(message)))
        .await
        .ok();
}

fn ending(finish: Finish) -> Result<Ending, WorkerError> {
    let status = RunStatus::try_from(finish.status())
        .ok()
        .filter(|status| status.is_ended())
        .ok_or_else(|| {
            WorkerError::InvalidFrame("Finish needs the status the run ended with".to_owned())
        })?;

    if finish
        .error_code
        .as_deref()
        .is_some_and(|code| [ATTEMPTS_EXHAUSTED, DRAINS_EXHAUSTED].contains(&code))
    {
        return Err(WorkerError::InvalidFrame(
            "Finish can't use an error code the runtime reserves".to_owned(),
        ));
    }

    Ok(Ending {
        status,
        cancel_reason: None,
        taken_by: None,
        error_code: finish.error_code,
        error: finish.error,
        result: finish.result,
    })
}

async fn acquire(
    worker: &WorkerService,
    inbound: &mut Streaming<LeaseRequest>,
    outbound: &Outbound,
) -> Option<Vec<String>> {
    let message = tokio::select! {
        message = inbound.message() => message,
        () = worker.stopping.cancelled() => {
            send(outbound, lease_response::Frame::Stopped(Stopped {})).await;
            return None;
        }
    };

    match message {
        Ok(Some(LeaseRequest {
            frame: Some(lease_request::Frame::Acquire(acquire)),
        })) if !acquire.graph_ids.is_empty() => Some(acquire.graph_ids),
        Ok(Some(_)) => {
            refuse(
                outbound,
                "a lease stream starts with Acquire naming at least one graph",
            )
            .await;
            None
        }
        Ok(None) | Err(_) => None,
    }
}

async fn wait_for_claim(
    worker: &WorkerService,
    graph_ids: &[String],
    inbound: &mut Streaming<LeaseRequest>,
    outbound: &Outbound,
) -> Option<Claim> {
    let mut receiver = worker.signals.subscribe();

    loop {
        if worker.stopping.is_cancelled() {
            send(outbound, lease_response::Frame::Stopped(Stopped {})).await;
            return None;
        }

        match claim(&worker.pool, &worker.registry, graph_ids, &worker.stopping).await {
            Ok(Some(claim)) => return Some(claim),
            Ok(None) => {}
            Err(error) => warn!(%error, "failed to claim a pending run"),
        }

        tokio::select! {
            () = signals::next(&mut receiver, Channel::Pending, |graph_id| {
                graph_ids.iter().any(|id| id == graph_id)
            }) => {}
            () = sleep(worker.streams.poll_interval) => {}
            () = worker.stopping.cancelled() => {}
            message = inbound.message() => {
                match message {
                    Ok(Some(LeaseRequest {
                        frame: Some(lease_request::Frame::Stop(_)),
                    })) => {
                        send(outbound, lease_response::Frame::Stopped(Stopped {})).await;
                    }
                    Ok(Some(_)) => refuse(outbound, "only Stop may come before Leased").await,
                    Ok(None) | Err(_) => {}
                }

                return None;
            }
        }
    }
}

async fn close(
    worker: &WorkerService,
    lease: Lease,
    closing: Closing,
    batch: &mut Batch,
    outbound: &Outbound,
) -> Result<Held, WorkerError> {
    let events = batch.take();

    let Some(run) = close_lease(&worker.pool, lease, closing, &events, &worker.leases).await?
    else {
        return Ok(Held::Lost);
    };

    worker.signals.wake(lease.run_id);

    send(
        outbound,
        lease_response::Frame::Done(Done {
            run: Some(run.into()),
        }),
    )
    .await;

    Ok(Held::Done)
}

async fn handle(
    worker: &WorkerService,
    lease: Lease,
    thread_id: ThreadId,
    frame: lease_request::Frame,
    batch: &mut Batch,
    outbound: &Outbound,
) -> Result<Option<Held>, WorkerError> {
    let reply = match frame {
        lease_request::Frame::Events(events) => {
            batch.push(events.events);

            if !batch.is_full(&worker.streams) {
                return Ok(None);
            }

            if !save(&worker.pool, lease, thread_id, &batch.take(), Save::Events).await? {
                return Ok(Some(Held::Lost));
            }

            None
        }
        lease_request::Frame::PutCheckpoint(checkpoint) => {
            let saved = save(
                &worker.pool,
                lease,
                thread_id,
                &batch.take(),
                Save::Checkpoint(&checkpoint),
            )
            .await?;

            if !saved {
                return Ok(Some(Held::Lost));
            }

            Some(lease_response::Frame::Saved(Saved {}))
        }
        lease_request::Frame::PutWrites(writes) => {
            let saved = save(
                &worker.pool,
                lease,
                thread_id,
                &batch.take(),
                Save::Writes(&writes),
            )
            .await?;

            if !saved {
                return Ok(Some(Held::Lost));
            }

            Some(lease_response::Frame::Saved(Saved {}))
        }
        lease_request::Frame::TakeSteers(_) => {
            let Some(runs) = take_steers(&worker.pool, lease, thread_id, &batch.take()).await?
            else {
                return Ok(Some(Held::Lost));
            };

            Some(lease_response::Frame::Steers(Steers { runs }))
        }
        lease_request::Frame::Finish(finish) => {
            let closing = Closing::Finish(ending(finish)?);

            return close(worker, lease, closing, batch, outbound)
                .await
                .map(Some);
        }
        lease_request::Frame::Requeue(_) => {
            return close(worker, lease, Closing::Requeue, batch, outbound)
                .await
                .map(Some);
        }
        lease_request::Frame::Retry(_) => {
            return close(worker, lease, Closing::Retry, batch, outbound)
                .await
                .map(Some);
        }
        lease_request::Frame::Stop(_) => return Ok(None),
        lease_request::Frame::Acquire(_) => {
            return Err(WorkerError::InvalidFrame(
                "Acquire comes once, before Leased".to_owned(),
            ));
        }
    };

    worker.signals.wake(lease.run_id);

    if let Some(frame) = reply
        && !send(outbound, frame).await
    {
        return Ok(Some(Held::Abandoned));
    }

    Ok(None)
}

async fn frames(
    worker: &WorkerService,
    lease: Lease,
    thread_id: ThreadId,
    control: &mut UnboundedReceiver<Control>,
    inbound: &mut Streaming<LeaseRequest>,
    outbound: &Outbound,
    batch: &mut Batch,
) -> Result<Held, WorkerError> {
    let mut cancel_due = None;

    loop {
        let linger_due = batch.due(worker.streams.batch_linger);

        tokio::select! {
            control = control.recv() => match control {
                Some(Control::Cancel(reason)) => {
                    if cancel_due.is_some() {
                        continue;
                    }

                    cancel_due = Some(Instant::now() + worker.leases.cancel_grace);

                    let cancel = Cancel {
                        reason: proto::CancelReason::from(reason).into(),
                    };

                    if !send(outbound, lease_response::Frame::Cancel(cancel)).await {
                        return Ok(Held::Abandoned);
                    }
                }
                Some(Control::Lost) | None => return Ok(Held::Lost),
            },
            message = inbound.message() => {
                let frame = match message {
                    Ok(Some(LeaseRequest { frame: Some(frame) })) => frame,
                    Ok(Some(LeaseRequest { frame: None })) => {
                        return Err(WorkerError::InvalidFrame("a frame is empty".to_owned()));
                    }
                    Ok(None) | Err(_) => return Ok(Held::Abandoned),
                };

                if let Some(held) = handle(worker, lease, thread_id, frame, batch, outbound).await? {
                    return Ok(held);
                }
            }
            () = sleep_until(linger_due.unwrap_or_else(Instant::now)), if linger_due.is_some() => {
                if !save(&worker.pool, lease, thread_id, &batch.take(), Save::Events).await? {
                    return Ok(Held::Lost);
                }

                worker.signals.wake(lease.run_id);
            }
            () = sleep_until(cancel_due.unwrap_or_else(Instant::now)), if cancel_due.is_some() => {
                return Ok(Held::Abandoned);
            }
            () = worker.stopping.cancelled() => return Ok(Held::Abandoned),
        }
    }
}

async fn abandon(worker: &WorkerService, lease: Lease, events: &[Event]) {
    match close_lease(
        &worker.pool,
        lease,
        Closing::Abandon,
        events,
        &worker.leases,
    )
    .await
    {
        Ok(_) => worker.signals.wake(lease.run_id),
        Err(error) => {
            warn!(%error, run_id = %lease.run_id, "failed to abandon a lease; the sweep will take the run back");
        }
    }
}

async fn hold(
    worker: &WorkerService,
    claim: Claim,
    inbound: &mut Streaming<LeaseRequest>,
    outbound: &Outbound,
) {
    let Claim {
        lease,
        thread_id,
        leased,
        mut control,
    } = claim;
    let mut batch = Batch::default();

    let held = if send(outbound, lease_response::Frame::Leased(leased)).await {
        frames(
            worker,
            lease,
            thread_id,
            &mut control,
            inbound,
            outbound,
            &mut batch,
        )
        .await
    } else {
        Ok(Held::Abandoned)
    };

    match held {
        Ok(Held::Done) => {}
        Ok(Held::Lost) => {
            send(outbound, lease_response::Frame::Lost(Lost {})).await;
        }
        Ok(Held::Abandoned) => {
            abandon(worker, lease, &batch.take()).await;
            send(outbound, lease_response::Frame::Lost(Lost {})).await;
        }
        Err(WorkerError::Database(error)) => {
            error!(%error, run_id = %lease.run_id, "a lease's database call failed; the sweep will take the run back");
            send(outbound, lease_response::Frame::Lost(Lost {})).await;
        }
        Err(error) => {
            abandon(worker, lease, &batch.take()).await;
            outbound.send(Err(error.into())).await.ok();
        }
    }
}

pub(crate) async fn lease(
    worker: WorkerService,
    mut inbound: Streaming<LeaseRequest>,
    outbound: Outbound,
) {
    let Some(graph_ids) = acquire(&worker, &mut inbound, &outbound).await else {
        return;
    };

    let Some(claim) = wait_for_claim(&worker, &graph_ids, &mut inbound, &outbound).await else {
        return;
    };

    let lease = claim.lease;

    hold(&worker, claim, &mut inbound, &outbound).await;

    worker.registry.release(lease);
}
