mod delta;
mod error;
mod read;
mod write;

use std::pin::Pin;

use sqlx::PgPool;
use tokio_stream::{Stream, StreamExt, iter};
use tonic::{Request, Response, Status};

use crate::{
    domain::ThreadId,
    proto::{
        DeleteThreadCheckpointsRequest, DeleteThreadCheckpointsResponse, GetCheckpointTupleRequest,
        GetCheckpointTupleResponse, GetDeltaChannelHistoryRequest, GetDeltaChannelHistoryResponse,
        ListCheckpointsRequest, ListCheckpointsResponse, PutCheckpointRequest,
        PutCheckpointResponse, PutWritesRequest, PutWritesResponse, checkpoint_service_server,
        parse_id,
    },
};

pub use error::CheckpointsError;

pub(crate) use write::{delete_thread_checkpoints as delete_thread, put_checkpoint, put_writes};

use read::ListFilter;

fn list_filter(request: ListCheckpointsRequest) -> Result<ListFilter, Status> {
    let metadata = request
        .metadata_filter
        .map(|filter| serde_json::from_slice(&filter))
        .transpose()
        .map_err(|_| Status::invalid_argument("metadata_filter must be JSON"))?;

    if request.limit.is_some_and(|limit| limit < 1) {
        return Err(Status::invalid_argument("limit must be at least 1"));
    }

    Ok(ListFilter {
        thread_id: request
            .thread_id
            .as_deref()
            .map(|id| parse_id("thread_id", id))
            .transpose()?,
        checkpoint_ns: request.checkpoint_ns,
        metadata,
        before_checkpoint_id: request.before_checkpoint_id,
        limit: request.limit.map(i64::from),
    })
}

pub struct CheckpointsService {
    pool: PgPool,
}

impl CheckpointsService {
    #[must_use]
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }
}

#[tonic::async_trait]
impl checkpoint_service_server::CheckpointService for CheckpointsService {
    type ListCheckpointsStream =
        Pin<Box<dyn Stream<Item = Result<ListCheckpointsResponse, Status>> + Send>>;

    async fn get_checkpoint_tuple(
        &self,
        request: Request<GetCheckpointTupleRequest>,
    ) -> Result<Response<GetCheckpointTupleResponse>, Status> {
        let request = request.into_inner();
        let thread_id = parse_id("thread_id", &request.thread_id)?;

        let tuple = read::get_tuple(
            &self.pool,
            thread_id,
            &request.checkpoint_ns,
            request.checkpoint_id.as_deref(),
        )
        .await
        .map_err(CheckpointsError::from)?;

        Ok(Response::new(GetCheckpointTupleResponse { tuple }))
    }

    async fn list_checkpoints(
        &self,
        request: Request<ListCheckpointsRequest>,
    ) -> Result<Response<Self::ListCheckpointsStream>, Status> {
        let filter = list_filter(request.into_inner())?;

        let rows = read::list(&self.pool, &filter)
            .await
            .map_err(CheckpointsError::from)?;

        let pool = self.pool.clone();
        let tuples = iter(rows).then(move |row| {
            let pool = pool.clone();

            async move {
                read::load(&pool, row)
                    .await
                    .map(|tuple| ListCheckpointsResponse { tuple: Some(tuple) })
                    .map_err(|error| CheckpointsError::from(error).into())
            }
        });

        Ok(Response::new(Box::pin(tuples)))
    }

    async fn get_delta_channel_history(
        &self,
        request: Request<GetDeltaChannelHistoryRequest>,
    ) -> Result<Response<GetDeltaChannelHistoryResponse>, Status> {
        let request = request.into_inner();
        let thread_id = parse_id("thread_id", &request.thread_id)?;

        let channels = delta::history(
            &self.pool,
            thread_id,
            &request.checkpoint_ns,
            request.checkpoint_id.as_deref(),
            &request.channels,
        )
        .await
        .map_err(CheckpointsError::from)?;

        Ok(Response::new(GetDeltaChannelHistoryResponse { channels }))
    }

    async fn put_checkpoint(
        &self,
        request: Request<PutCheckpointRequest>,
    ) -> Result<Response<PutCheckpointResponse>, Status> {
        let request = request.into_inner();
        let thread_id = parse_id("thread_id", &request.thread_id)?;
        let checkpoint = request
            .checkpoint
            .ok_or_else(|| Status::invalid_argument("checkpoint is missing"))?;

        write::put_unleased(&self.pool, thread_id, &checkpoint).await?;

        Ok(Response::new(PutCheckpointResponse {}))
    }

    async fn put_writes(
        &self,
        request: Request<PutWritesRequest>,
    ) -> Result<Response<PutWritesResponse>, Status> {
        let request = request.into_inner();
        let thread_id = parse_id("thread_id", &request.thread_id)?;
        let writes = request
            .writes
            .ok_or_else(|| Status::invalid_argument("writes is missing"))?;

        write::put_writes_unleased(&self.pool, thread_id, &writes).await?;

        Ok(Response::new(PutWritesResponse {}))
    }

    async fn delete_thread_checkpoints(
        &self,
        request: Request<DeleteThreadCheckpointsRequest>,
    ) -> Result<Response<DeleteThreadCheckpointsResponse>, Status> {
        let thread_id: ThreadId = parse_id("thread_id", &request.get_ref().thread_id)?;

        write::delete_unleased(&self.pool, thread_id).await?;

        Ok(Response::new(DeleteThreadCheckpointsResponse {}))
    }
}
