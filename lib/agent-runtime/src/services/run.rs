use std::time::{Duration, SystemTime};

use sqlx::PgPool;
use time::OffsetDateTime;
use tokio::{
    sync::mpsc::{self, Sender},
    time::{Instant, sleep},
};
use tokio_stream::wrappers::ReceiverStream;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tonic::{Request, Response, Status};

use crate::{
    config::Streams,
    models::{self, Run, RunId},
    proto::{
        self,
        run::v1::{
            AcknowledgeEndedRunsRequest, AcknowledgeEndedRunsResponse, CancelRunRequest,
            CancelRunResponse, CreateRunRequest, CreateRunResponse, GetRunRequest, GetRunResponse,
            ListRunsRequest, ListRunsResponse, PullEndedRunsRequest, PullEndedRunsResponse,
            SendRunNowRequest, SendRunNowResponse, StreamRunRequest, StreamRunResponse,
            UpdateRunRequest, UpdateRunResponse, run_service_server,
            stream_run_response::{self, End},
        },
    },
    signals::{self, Channel, Signals},
    storage::{
        StorageError,
        events::{EVENTS_PER_READ, read_events, read_row},
        runs::{self, Cursor, Filter, NewRun},
    },
};

use super::error::parse_id;

const DEFAULT_PAGE_SIZE: u16 = 100;
const MAX_PAGE_SIZE: u16 = 1000;
const STREAM_FRAMES_BUFFER: usize = 64;

fn new_run(request: CreateRunRequest, traceparent: Option<String>) -> Result<NewRun, Status> {
    let multitask_strategy = models::MultitaskStrategy::from(request.multitask_strategy());

    if request.graph_id.is_empty() {
        return Err(Status::invalid_argument("graph_id must not be empty"));
    }

    if request.yields
        && matches!(
            multitask_strategy,
            models::MultitaskStrategy::Steer | models::MultitaskStrategy::Now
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
            .map(models::RunStatus::try_from)
            .collect::<Result<_, _>>()?,
        graph_ids: request.graph_ids.clone(),
        created_before,
        latest_per_thread: request.latest_per_thread,
        after,
        page_size,
    })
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
    retry_after: Duration,
    tasks: TaskTracker,
    stopping: CancellationToken,
}

impl RunService {
    #[must_use]
    pub fn new(
        pool: PgPool,
        signals: Signals,
        streams: Streams,
        retry_after: Duration,
        tasks: TaskTracker,
        stopping: CancellationToken,
    ) -> Self {
        Self {
            pool,
            signals,
            streams,
            retry_after,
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
                .map_err(StorageError::from)?
                .ok_or(StorageError::RunNotFound)?;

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
                    .map_err(StorageError::from)?;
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
                let (run, _) = runs::get(&self.pool, run_id, false).await?;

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

    async fn pull(
        &self,
        graph_ids: &[String],
        limit: i64,
        wait: Duration,
    ) -> Result<Vec<Run>, sqlx::Error> {
        let deadline = Instant::now() + wait;
        let mut receiver = self.signals.subscribe();

        loop {
            let runs = runs::pull_ended(&self.pool, graph_ids, limit, self.retry_after).await?;
            let remaining = deadline.saturating_duration_since(Instant::now());

            if !runs.is_empty() || remaining.is_zero() || self.stopping.is_cancelled() {
                return Ok(runs);
            }

            tokio::select! {
                () = signals::next(&mut receiver, Channel::EndedRuns, |graph_id| {
                    graph_ids.iter().any(|id| id == graph_id)
                }) => {}
                () = sleep(remaining.min(self.streams.poll_interval)) => {}
                () = self.stopping.cancelled() => {}
            }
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
        let (run, created) = runs::create(&self.pool, new).await?;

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

        let (run, input) = runs::get(&self.pool, run_id, request.include_input).await?;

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
            .map_err(StorageError::from)?;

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

        let run = runs::update(&self.pool, run_id, request.input).await?;

        Ok(Response::new(UpdateRunResponse {
            run: Some(run.into()),
        }))
    }

    async fn send_run_now(
        &self,
        request: Request<SendRunNowRequest>,
    ) -> Result<Response<SendRunNowResponse>, Status> {
        let run_id = parse_id("run_id", &request.get_ref().run_id)?;

        let run = runs::send_now(&self.pool, run_id).await?;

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

        let run = runs::cancel(&self.pool, run_id, request.queued_only).await?;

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

    async fn pull_ended_runs(
        &self,
        request: Request<PullEndedRunsRequest>,
    ) -> Result<Response<PullEndedRunsResponse>, Status> {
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

        let runs = self
            .pull(&request.graph_ids, i64::from(request.limit), wait)
            .await
            .map_err(StorageError::from)?;

        let retry_after = prost_types::Duration::try_from(self.retry_after)
            .map_err(|_| Status::internal("ended_runs.retry_after is too long to send"))?;

        Ok(Response::new(PullEndedRunsResponse {
            runs: runs.into_iter().map(proto::run::v1::Run::from).collect(),
            retry_after: Some(retry_after),
        }))
    }

    async fn acknowledge_ended_runs(
        &self,
        request: Request<AcknowledgeEndedRunsRequest>,
    ) -> Result<Response<AcknowledgeEndedRunsResponse>, Status> {
        let run_ids: Vec<RunId> = request
            .get_ref()
            .run_ids
            .iter()
            .map(|id| parse_id("run_ids", id))
            .collect::<Result<_, _>>()?;

        runs::acknowledge_ended(&self.pool, &run_ids).await?;

        Ok(Response::new(AcknowledgeEndedRunsResponse {}))
    }
}
