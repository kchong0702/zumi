mod create;
mod end;
mod error;
mod list;
mod queue;
mod stream;

use std::time::SystemTime;

use sqlx::PgPool;
use time::OffsetDateTime;
use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tonic::{Request, Response, Status};

use crate::{
    config::Streams,
    domain,
    ends::EndsService,
    proto::{
        self, AcknowledgeEndedRunsRequest, AcknowledgeEndedRunsResponse, CancelRunRequest,
        CancelRunResponse, CreateRunRequest, CreateRunResponse, GetRunRequest, GetRunResponse,
        ListRunsRequest, ListRunsResponse, PullEndedRunsRequest, PullEndedRunsResponse,
        SendRunNowRequest, SendRunNowResponse, StreamRunRequest, StreamRunResponse,
        UpdateRunRequest, UpdateRunResponse, parse_id, run_service_server,
    },
    signals::Signals,
};

pub use error::RunsError;

pub(crate) use end::{Ending, end};
pub(crate) use list::find;
pub(crate) use queue::{
    LockedRun, ensure_thread, lock_thread, lock_unended_runs, promote, request_stop, step_aside,
};

use create::NewRun;
use list::{Cursor, Filter};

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
            domain::MultitaskStrategy::Steer | domain::MultitaskStrategy::Now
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

#[derive(Clone)]
pub struct RunsService {
    pool: PgPool,
    signals: Signals,
    streams: Streams,
    ends: EndsService,
    tasks: TaskTracker,
    stopping: CancellationToken,
}

impl RunsService {
    #[must_use]
    pub fn new(
        pool: PgPool,
        signals: Signals,
        streams: Streams,
        ends: EndsService,
        tasks: TaskTracker,
        stopping: CancellationToken,
    ) -> Self {
        Self {
            pool,
            signals,
            streams,
            ends,
            tasks,
            stopping,
        }
    }
}

#[tonic::async_trait]
impl run_service_server::RunService for RunsService {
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
        let (run, created) = create::create(&self.pool, new).await?;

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

        let (run, input) = list::get(&self.pool, run_id, request.include_input).await?;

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

        let (runs, next) = list::list(&self.pool, &filter)
            .await
            .map_err(RunsError::from)?;

        Ok(Response::new(ListRunsResponse {
            runs: runs.into_iter().map(proto::Run::from).collect(),
            next_page_token: next.map_or_default(Cursor::token),
        }))
    }

    async fn update_run(
        &self,
        request: Request<UpdateRunRequest>,
    ) -> Result<Response<UpdateRunResponse>, Status> {
        let request = request.into_inner();
        let run_id = parse_id("run_id", &request.run_id)?;

        let run = create::update(&self.pool, run_id, request.input).await?;

        Ok(Response::new(UpdateRunResponse {
            run: Some(run.into()),
        }))
    }

    async fn send_run_now(
        &self,
        request: Request<SendRunNowRequest>,
    ) -> Result<Response<SendRunNowResponse>, Status> {
        let run_id = parse_id("run_id", &request.get_ref().run_id)?;

        let run = create::send_now(&self.pool, run_id).await?;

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

        let run = create::cancel(&self.pool, run_id, request.queued_only).await?;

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

        self.tasks.spawn(stream::follow(
            self.clone(),
            run_id,
            request.after_event_id,
            outbound,
        ));

        Ok(Response::new(ReceiverStream::new(frames)))
    }

    async fn pull_ended_runs(
        &self,
        request: Request<PullEndedRunsRequest>,
    ) -> Result<Response<PullEndedRunsResponse>, Status> {
        self.ends.pull(request).await
    }

    async fn acknowledge_ended_runs(
        &self,
        request: Request<AcknowledgeEndedRunsRequest>,
    ) -> Result<Response<AcknowledgeEndedRunsResponse>, Status> {
        self.ends.acknowledge(request).await
    }
}
