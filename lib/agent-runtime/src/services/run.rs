use std::time::SystemTime;

use sqlx::{PgConnection, PgPool};
use time::OffsetDateTime;
use tokio::{
    sync::mpsc::{self, Sender},
    time::sleep,
};
use tokio_stream::wrappers::ReceiverStream;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tonic::{Request, Response, Status};

use crate::{
    config::Streams,
    db::signals::{self, Channel, Signals},
    domain::{
        self, CancelReason, Ending, NewRunPlacement, Refusal, Run, RunId, RunStatus, ThreadStatus,
        decide_new_run,
    },
    proto::{
        self,
        run::v1::{
            CancelRunRequest, CancelRunResponse, CreateRunRequest, CreateRunResponse,
            GetRunRequest, GetRunResponse, ListRunsRequest, ListRunsResponse, SendRunNowRequest,
            SendRunNowResponse, StreamRunRequest, StreamRunResponse, UpdateRunRequest,
            UpdateRunResponse, run_service_server,
            stream_run_response::{self, End},
        },
    },
    repositories::{
        events::{EVENTS_PER_READ, read_events, read_row},
        runs::{
            self, Cursor, Filter, LockedRun, NewRun, find, find_input, insert, lock_active_run,
            lock_run, request_stop, set_interrupt, thread_id_of, update_input,
        },
        threads::{LockedThread, ensure_thread, lock_thread},
    },
};

use super::{
    error::{ServiceError, parse_id},
    queue::{end, start, supersede},
};

const DEFAULT_PAGE_SIZE: u16 = 100;
const MAX_PAGE_SIZE: u16 = 1000;
const STREAM_FRAMES_BUFFER: usize = 64;

fn new_run(request: CreateRunRequest, traceparent: Option<String>) -> Result<NewRun, Status> {
    let multitask_strategy = domain::MultitaskStrategy::from(request.multitask_strategy());

    if request.graph_id.is_empty() {
        return Err(Status::invalid_argument("graph_id must not be empty"));
    }

    if request.yields
        && matches!(
            multitask_strategy,
            domain::MultitaskStrategy::Steer | domain::MultitaskStrategy::Interrupt
        )
    {
        return Err(Status::invalid_argument(
            "a run that yields must use the reject or enqueue strategy",
        ));
    }

    if request.yields && request.interrupted_by.is_some() {
        return Err(Status::invalid_argument(
            "a run that yields can't answer an interrupted thread",
        ));
    }

    Ok(NewRun {
        id: parse_id("run_id", &request.run_id)?,
        thread_id: parse_id("thread_id", &request.thread_id)?,
        interrupted_by: request
            .interrupted_by
            .as_deref()
            .map(|id| parse_id("interrupted_by", id))
            .transpose()?,
        graph_id: request.graph_id,
        input: request.input,
        multitask_strategy,
        yields: request.yields,
        traceparent,
    })
}

fn filter(request: &ListRunsRequest) -> Result<Filter, Status> {
    let page_size = match u16::try_from(request.page_size) {
        Ok(0) => DEFAULT_PAGE_SIZE,
        Ok(size) => size.min(MAX_PAGE_SIZE),
        Err(_) if request.page_size > 0 => MAX_PAGE_SIZE,
        Err(_) => return Err(Status::invalid_argument("page_size must not be negative")),
    };

    let after =
        match request.page_token.as_str() {
            "" => None,
            token => Some(Cursor::parse(token).ok_or_else(|| {
                Status::invalid_argument("page_token is not one this server sent")
            })?),
        };

    let created_before = request
        .created_before
        .map(SystemTime::try_from)
        .transpose()
        .map_err(|_| Status::invalid_argument("created_before is not a valid time"))?
        .map(OffsetDateTime::from);

    Ok(Filter {
        thread_ids: request
            .thread_ids
            .iter()
            .map(|id| parse_id("thread_ids", id))
            .collect::<Result<_, _>>()?,
        run_ids: request
            .run_ids
            .iter()
            .map(|id| parse_id("run_ids", id))
            .collect::<Result<_, _>>()?,
        statuses: request
            .statuses()
            .map(domain::RunStatus::try_from)
            .collect::<Result<_, _>>()?,
        graph_ids: request.graph_ids.clone(),
        created_before,
        latest_per_thread: request.latest_per_thread,
        after,
        page_size,
    })
}

async fn lock_existing(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<(LockedThread, LockedRun), ServiceError> {
    let thread_id = thread_id_of(&mut *connection, run_id)
        .await?
        .ok_or(ServiceError::RunNotFound)?;

    let thread = lock_thread(connection, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(ServiceError::RunNotFound)?;

    let run = lock_run(connection, run_id)
        .await?
        .ok_or(ServiceError::RunNotFound)?;

    Ok((thread, run))
}

async fn read(connection: &mut PgConnection, run_id: RunId) -> Result<Run, ServiceError> {
    find(connection, run_id)
        .await?
        .ok_or(ServiceError::RunNotFound)
}

async fn create(pool: &PgPool, run: NewRun) -> Result<(Run, bool), ServiceError> {
    let mut transaction = pool.begin().await?;

    ensure_thread(&mut transaction, run.thread_id).await?;

    let thread = lock_thread(&mut transaction, run.thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(ServiceError::ThreadNotFound)?;

    if let Some(existing) = find(&mut transaction, run.id).await? {
        if existing.thread_id != run.thread_id {
            return Err(ServiceError::RunOnOtherThread);
        }

        return Ok((existing, false));
    }

    let active = lock_active_run(&mut transaction, run.thread_id).await?;
    let placement = decide_new_run(
        thread.status,
        thread.interrupted_by,
        active.as_ref().map(|active| active.yields),
        run.multitask_strategy,
        run.yields,
        run.interrupted_by,
    )
    .map_err(|refusal| match refusal {
        Refusal::Changed => ServiceError::ThreadChanged {
            status: thread.status,
            interrupted_by: thread.interrupted_by,
        },
        Refusal::NotIdle => ServiceError::ThreadNotIdle {
            status: thread.status,
            active_run_id: active.as_ref().map(|active| active.id),
        },
        Refusal::NotFound => ServiceError::ThreadNotFound,
    })?;

    if !insert(&mut transaction, &run).await? {
        return Err(ServiceError::RunOnOtherThread);
    }

    match (placement, &active) {
        (NewRunPlacement::Start, _) => {
            start(&mut transaction, run.thread_id, run.id, &run.graph_id).await?;
        }
        (NewRunPlacement::Queue { supersede: true }, Some(active)) => {
            supersede(&mut transaction, active).await?;
        }
        (NewRunPlacement::Queue { .. }, _) => {}
    }

    let created = read(&mut transaction, run.id).await?;

    transaction.commit().await?;

    Ok((created, true))
}

async fn update(pool: &PgPool, run_id: RunId, input: Vec<u8>) -> Result<Run, ServiceError> {
    let mut transaction = pool.begin().await?;

    let (_, run) = lock_existing(&mut transaction, run_id).await?;

    if run.status != RunStatus::Queued {
        return Err(ServiceError::RunNotQueued);
    }

    update_input(&mut transaction, run_id, &input).await?;

    let updated = read(&mut transaction, run_id).await?;

    transaction.commit().await?;

    Ok(updated)
}

async fn send_now(pool: &PgPool, run_id: RunId) -> Result<Run, ServiceError> {
    let mut transaction = pool.begin().await?;

    let (thread, run) = lock_existing(&mut transaction, run_id).await?;

    if run.status != RunStatus::Queued {
        return Err(ServiceError::RunNotQueued);
    }

    if run.yields {
        return Err(ServiceError::YieldsSentNow);
    }

    set_interrupt(&mut transaction, run_id).await?;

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

async fn cancel(pool: &PgPool, run_id: RunId, queued_only: bool) -> Result<Run, ServiceError> {
    let mut transaction = pool.begin().await?;

    let (_, run) = lock_existing(&mut transaction, run_id).await?;

    if queued_only && run.status != RunStatus::Queued {
        return Err(ServiceError::RunNotQueued);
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

async fn get(
    pool: &PgPool,
    run_id: RunId,
    include_input: bool,
) -> Result<(Run, Option<Vec<u8>>), ServiceError> {
    let mut connection = pool.acquire().await?;

    let run = find(&mut connection, run_id)
        .await?
        .ok_or(ServiceError::RunNotFound)?;

    if !include_input {
        return Ok((run, None));
    }

    let input = find_input(&mut connection, run_id).await?;

    Ok((run, input))
}

type Outbound = Sender<Result<StreamRunResponse, Status>>;

async fn send(outbound: &Outbound, frame: stream_run_response::Frame) -> bool {
    outbound
        .send(Ok(StreamRunResponse { frame: Some(frame) }))
        .await
        .is_ok()
}

#[derive(Clone)]
pub struct RunService {
    pool: PgPool,
    signals: Signals,
    streams: Streams,
    tasks: TaskTracker,
    stopping: CancellationToken,
}

impl RunService {
    #[must_use]
    pub fn new(
        pool: PgPool,
        signals: Signals,
        streams: Streams,
        tasks: TaskTracker,
        stopping: CancellationToken,
    ) -> Self {
        Self {
            pool,
            signals,
            streams,
            tasks,
            stopping,
        }
    }

    async fn follow_run(
        &self,
        run_id: RunId,
        after_event_id: i64,
        outbound: &Outbound,
    ) -> Result<(), Status> {
        let mut receiver = self.signals.subscribe();
        let payload = run_id.to_string();
        let mut after = after_event_id;
        let mut shown = None;

        loop {
            let row = read_row(&self.pool, run_id, self.streams.events_retention)
                .await
                .map_err(ServiceError::from)?
                .ok_or(ServiceError::RunNotFound)?;

            if shown != Some((row.status, row.attempt)) {
                shown = Some((row.status, row.attempt));

                let status = stream_run_response::Status {
                    status: proto::run::v1::RunStatus::from(row.status).into(),
                    attempt: row.attempt,
                    last_event_id: row.last_event_id,
                };

                if !send(outbound, stream_run_response::Frame::Status(status)).await {
                    return Ok(());
                }
            }

            loop {
                let events = read_events(&self.pool, run_id, after)
                    .await
                    .map_err(ServiceError::from)?;
                let more = events.len() == usize::from(EVENTS_PER_READ);

                for event in events {
                    after = event.id;

                    if !send(outbound, stream_run_response::Frame::Event(event)).await {
                        return Ok(());
                    }
                }

                if !more {
                    break;
                }
            }

            if row.status.is_ended() {
                let (run, _) = get(&self.pool, run_id, false).await?;

                let end = End {
                    run: Some(run.into()),
                    events_pruned: row.pruned,
                };

                send(outbound, stream_run_response::Frame::End(end)).await;

                return Ok(());
            }

            tokio::select! {
                () = signals::next(&mut receiver, Channel::Events, |id| id == payload) => {}
                () = sleep(self.streams.poll_interval) => {}
                () = outbound.closed() => return Ok(()),
                () = self.stopping.cancelled() => {
                    return Err(Status::unavailable("the runtime is stopping"));
                }
            }
        }
    }

    async fn follow(self, run_id: RunId, after_event_id: i64, outbound: Outbound) {
        if let Err(status) = self.follow_run(run_id, after_event_id, &outbound).await {
            outbound.send(Err(status)).await.ok();
        }
    }
}

#[tonic::async_trait]
impl run_service_server::RunService for RunService {
    type StreamRunStream = ReceiverStream<Result<StreamRunResponse, Status>>;

    async fn create_run(
        &self,
        request: Request<CreateRunRequest>,
    ) -> Result<Response<CreateRunResponse>, Status> {
        let traceparent = request
            .metadata()
            .get("traceparent")
            .and_then(|value| value.to_str().ok())
            .map(str::to_owned);

        let new = new_run(request.into_inner(), traceparent)?;
        let (run, created) = create(&self.pool, new).await?;

        Ok(Response::new(CreateRunResponse {
            run: Some(run.into()),
            created,
        }))
    }

    async fn get_run(
        &self,
        request: Request<GetRunRequest>,
    ) -> Result<Response<GetRunResponse>, Status> {
        let request = request.into_inner();
        let run_id = parse_id("run_id", &request.run_id)?;

        let (run, input) = get(&self.pool, run_id, request.include_input).await?;

        Ok(Response::new(GetRunResponse {
            run: Some(run.into()),
            input,
        }))
    }

    async fn list_runs(
        &self,
        request: Request<ListRunsRequest>,
    ) -> Result<Response<ListRunsResponse>, Status> {
        let filter = filter(request.get_ref())?;

        let (runs, next) = runs::list(&self.pool, &filter)
            .await
            .map_err(ServiceError::from)?;

        Ok(Response::new(ListRunsResponse {
            runs: runs.into_iter().map(proto::run::v1::Run::from).collect(),
            next_page_token: next.map_or_default(Cursor::token),
        }))
    }

    async fn update_run(
        &self,
        request: Request<UpdateRunRequest>,
    ) -> Result<Response<UpdateRunResponse>, Status> {
        let request = request.into_inner();
        let run_id = parse_id("run_id", &request.run_id)?;

        let run = update(&self.pool, run_id, request.input).await?;

        Ok(Response::new(UpdateRunResponse {
            run: Some(run.into()),
        }))
    }

    async fn send_run_now(
        &self,
        request: Request<SendRunNowRequest>,
    ) -> Result<Response<SendRunNowResponse>, Status> {
        let run_id = parse_id("run_id", &request.get_ref().run_id)?;

        let run = send_now(&self.pool, run_id).await?;

        Ok(Response::new(SendRunNowResponse {
            run: Some(run.into()),
        }))
    }

    async fn cancel_run(
        &self,
        request: Request<CancelRunRequest>,
    ) -> Result<Response<CancelRunResponse>, Status> {
        let request = request.into_inner();
        let run_id = parse_id("run_id", &request.run_id)?;

        let run = cancel(&self.pool, run_id, request.queued_only).await?;

        Ok(Response::new(CancelRunResponse {
            run: Some(run.into()),
        }))
    }

    async fn stream_run(
        &self,
        request: Request<StreamRunRequest>,
    ) -> Result<Response<Self::StreamRunStream>, Status> {
        let request = request.into_inner();
        let run_id = parse_id("run_id", &request.run_id)?;

        if request.after_event_id < 0 {
            return Err(Status::invalid_argument(
                "after_event_id must not be negative",
            ));
        }

        let (outbound, frames) = mpsc::channel(STREAM_FRAMES_BUFFER);

        self.tasks.spawn(
            self.clone()
                .follow(run_id, request.after_event_id, outbound),
        );

        Ok(Response::new(ReceiverStream::new(frames)))
    }
}
