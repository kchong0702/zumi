mod cancels;
mod close;
mod error;
mod heartbeat;
mod leases;
mod sweep;

use std::time::Duration;

use sqlx::PgPool;
use tokio::{
    sync::{
        mpsc::{self, Sender, UnboundedReceiver},
        watch,
    },
    time::{Instant, sleep, sleep_until},
};
use tokio_stream::wrappers::ReceiverStream;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tonic::{Request, Response, Status, Streaming};
use tracing::{error, warn};

use crate::{
    config::{self, Streams},
    db::signals::{self, Channel, Signals},
    domain::{CancelReason, Ending, Lease, Run, RunId, RunStatus, ThreadId},
    proto::{
        self,
        checkpoint::v1::{PutCheckpoint, PutWrites},
        run::v1::{Event, TakenRun},
        worker::v1::{
            AcknowledgeRunEndsRequest, AcknowledgeRunEndsResponse, LeaseRequest, LeaseResponse,
            PullRunEndsRequest, PullRunEndsResponse, lease_request,
            lease_response::{self, Cancel, Done, Lost, Saved, Steers, Stopped},
            worker_service_server,
        },
    },
    repositories::{
        checkpoints::put_checkpoint,
        events::insert_events,
        runs::{self, LockedRun, clear_end_due, fence, lock_queued_steers},
        threads::{lock_deleted_threads, lock_thread, purge},
        writes::put_writes,
    },
};

use super::{
    checkpoint::{new_checkpoint, validate_writes},
    error::{ServiceError, parse_id},
    queue::end,
};

use cancels::listen_for_cancels;
use close::{Closing, close_lease, ending};
use heartbeat::{fail_stop, renew_leases};
use leases::{Claim, Control, Leases};
use sweep::sweep;

pub(crate) use error::WorkerError;

const LEASE_FRAMES_BUFFER: usize = 16;

#[derive(Debug, Default)]
struct Batch {
    events: Vec<Event>,
    bytes: usize,
    since: Option<Instant>,
}

impl Batch {
    fn push(&mut self, events: Vec<Event>) {
        self.bytes += events
            .iter()
            .map(|event| event.r#type.len() + event.payload.len())
            .sum::<usize>();
        self.since.get_or_insert_with(Instant::now);
        self.events.extend(events);
    }

    fn is_full(&self, streams: &Streams) -> bool {
        self.events.len() >= streams.batch_size || self.bytes >= streams.batch_bytes
    }

    fn due(&self, linger: Duration) -> Option<Instant> {
        self.since.map(|since| since + linger)
    }

    fn take(&mut self) -> Vec<Event> {
        self.bytes = 0;
        self.since = None;

        std::mem::take(&mut self.events)
    }
}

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

        match worker
            .leases
            .claim(&worker.pool, graph_ids, &worker.stopping)
            .await
        {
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

    let Some(run) = close_lease(&worker.pool, lease, closing, &events, &worker.settings).await?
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

enum Save<'a> {
    Events,
    Checkpoint(&'a PutCheckpoint),
    Writes(&'a PutWrites),
}

async fn save(
    pool: &PgPool,
    lease: Lease,
    thread_id: ThreadId,
    events: &[Event],
    save: Save<'_>,
) -> Result<bool, ServiceError> {
    let mut transaction = pool.begin().await?;

    if fence(&mut transaction, lease).await?.is_none() {
        return Ok(false);
    }

    insert_events(&mut transaction, lease, events).await?;

    match save {
        Save::Events => {}
        Save::Checkpoint(checkpoint) => {
            put_checkpoint(
                &mut transaction,
                thread_id,
                Some(lease.run_id),
                &new_checkpoint(checkpoint)?,
            )
            .await?;
        }
        Save::Writes(writes) => {
            validate_writes(writes)?;
            put_writes(&mut transaction, thread_id, writes).await?;
        }
    }

    transaction.commit().await?;

    Ok(true)
}

async fn take_steers(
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

    insert_events(&mut transaction, lease, events).await?;

    if cancel_reason.is_some() {
        transaction.commit().await?;

        return Ok(Some(Vec::new()));
    }

    let steers = lock_queued_steers(&mut transaction, thread_id).await?;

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

                    cancel_due = Some(Instant::now() + worker.settings.cancel_grace);

                    let cancel = Cancel {
                        reason: proto::run::v1::CancelReason::from(reason).into(),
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
        &worker.settings,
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

async fn lease(worker: WorkerService, mut inbound: Streaming<LeaseRequest>, outbound: Outbound) {
    let Some(graph_ids) = acquire(&worker, &mut inbound, &outbound).await else {
        return;
    };

    let Some(claim) = wait_for_claim(&worker, &graph_ids, &mut inbound, &outbound).await else {
        return;
    };

    let lease = claim.lease;

    hold(&worker, claim, &mut inbound, &outbound).await;

    worker.leases.release(lease);
}

async fn pull(
    worker: &WorkerService,
    graph_ids: &[String],
    limit: i64,
    wait: Duration,
) -> Result<Vec<Run>, sqlx::Error> {
    let deadline = Instant::now() + wait;
    let mut receiver = worker.signals.subscribe();

    loop {
        let runs = runs::pull_ends(&worker.pool, graph_ids, limit, worker.ack_deadline).await?;
        let remaining = deadline.saturating_duration_since(Instant::now());

        if !runs.is_empty() || remaining.is_zero() || worker.stopping.is_cancelled() {
            return Ok(runs);
        }

        tokio::select! {
            () = signals::next(&mut receiver, Channel::RunEnds, |graph_id| {
                graph_ids.iter().any(|id| id == graph_id)
            }) => {}
            () = sleep(remaining.min(worker.streams.poll_interval)) => {}
            () = worker.stopping.cancelled() => {}
        }
    }
}

async fn acknowledge_ends(pool: &PgPool, run_ids: &[RunId]) -> Result<(), ServiceError> {
    let mut transaction = pool.begin().await?;

    let deleted_threads = lock_deleted_threads(&mut transaction, run_ids).await?;

    clear_end_due(&mut transaction, run_ids).await?;

    purge(&mut transaction, &deleted_threads).await?;

    transaction.commit().await?;

    Ok(())
}

#[derive(Clone)]
pub struct WorkerService {
    pool: PgPool,
    signals: Signals,
    leases: Leases,
    settings: config::Leases,
    streams: Streams,
    ack_deadline: Duration,
    tasks: TaskTracker,
    stopping: CancellationToken,
}

impl WorkerService {
    #[must_use]
    pub fn start(
        pool: PgPool,
        signals: Signals,
        settings: config::Leases,
        streams: Streams,
        ack_deadline: Duration,
        tasks: TaskTracker,
        stopping: CancellationToken,
    ) -> Self {
        let worker = Self {
            pool,
            signals,
            leases: Leases::default(),
            settings,
            streams,
            ack_deadline,
            tasks,
            stopping,
        };
        let (renewed, renewals) = watch::channel(Instant::now());

        worker.tasks.spawn(renew_leases(
            worker.pool.clone(),
            worker.leases.clone(),
            worker.settings,
            worker.stopping.clone(),
            renewed,
        ));
        worker.tasks.spawn(fail_stop(
            worker.leases.clone(),
            worker.settings,
            worker.stopping.clone(),
            renewals,
        ));
        worker.tasks.spawn(listen_for_cancels(
            worker.pool.clone(),
            worker.signals.clone(),
            worker.leases.clone(),
            worker.stopping.clone(),
        ));
        worker.tasks.spawn(sweep(
            worker.pool.clone(),
            worker.settings,
            worker.streams,
            worker.stopping.clone(),
        ));

        worker
    }
}

#[tonic::async_trait]
impl worker_service_server::WorkerService for WorkerService {
    type LeaseStream = ReceiverStream<Result<LeaseResponse, Status>>;

    async fn lease(
        &self,
        request: Request<Streaming<LeaseRequest>>,
    ) -> Result<Response<Self::LeaseStream>, Status> {
        let (outbound, frames) = mpsc::channel(LEASE_FRAMES_BUFFER);

        self.tasks
            .spawn(lease(self.clone(), request.into_inner(), outbound));

        Ok(Response::new(ReceiverStream::new(frames)))
    }

    async fn pull_run_ends(
        &self,
        request: Request<PullRunEndsRequest>,
    ) -> Result<Response<PullRunEndsResponse>, Status> {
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

        let runs = pull(self, &request.graph_ids, i64::from(request.limit), wait)
            .await
            .map_err(ServiceError::from)?;

        let ack_deadline = prost_types::Duration::try_from(self.ack_deadline)
            .map_err(|_| Status::internal("worker.ack_deadline is too long to send"))?;

        Ok(Response::new(PullRunEndsResponse {
            runs: runs.into_iter().map(proto::run::v1::Run::from).collect(),
            ack_deadline: Some(ack_deadline),
        }))
    }

    async fn acknowledge_run_ends(
        &self,
        request: Request<AcknowledgeRunEndsRequest>,
    ) -> Result<Response<AcknowledgeRunEndsResponse>, Status> {
        let run_ids: Vec<RunId> = request
            .get_ref()
            .run_ids
            .iter()
            .map(|id| parse_id("run_ids", id))
            .collect::<Result<_, _>>()?;

        acknowledge_ends(&self.pool, &run_ids).await?;

        Ok(Response::new(AcknowledgeRunEndsResponse {}))
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use crate::{config::Streams, proto::run::v1::Event};

    use super::Batch;

    fn streams() -> Streams {
        Streams {
            poll_interval: Duration::from_secs(1),
            batch_size: 3,
            batch_bytes: 10,
            batch_linger: Duration::from_millis(50),
            events_retention: Duration::from_hours(1),
        }
    }

    fn event(payload: &str) -> Event {
        Event {
            r#type: "t".to_owned(),
            payload: payload.as_bytes().to_vec(),
        }
    }

    #[test]
    fn a_batch_is_full_at_its_size_or_its_bytes() {
        for (events, full) in [
            (vec![event("a")], false),
            (vec![event("a"), event("b"), event("c")], true),
            (vec![event("123456789")], true),
        ] {
            let mut batch = Batch::default();
            batch.push(events);

            assert_eq!(batch.is_full(&streams()), full);
        }
    }

    #[test]
    fn a_batch_lingers_from_its_first_event_until_taken() {
        let mut batch = Batch::default();

        assert_eq!(batch.due(Duration::from_millis(50)), None);

        batch.push(vec![event("a")]);
        let due = batch.due(Duration::from_millis(50));
        batch.push(vec![event("b")]);

        assert!(due.is_some());
        assert_eq!(batch.due(Duration::from_millis(50)), due);
        assert_eq!(batch.take().len(), 2);
        assert_eq!(batch.due(Duration::from_millis(50)), None);
        assert!(!batch.is_full(&streams()));
    }
}
