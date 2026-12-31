use sqlx::PgPool;
use tonic::{Request, Response, Status};

use crate::{
    proto::thread::v1::{
        CancelThreadRequest, CancelThreadResponse, DeleteThreadRequest, DeleteThreadResponse,
        GetThreadRequest, GetThreadResponse, ReleaseThreadRequest, ReleaseThreadResponse,
        thread_service_server,
    },
    storage::threads,
};

use super::error::parse_id;

pub struct ThreadService {
    pool: PgPool,
}

impl ThreadService {
    #[must_use]
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }
}

#[tonic::async_trait]
impl thread_service_server::ThreadService for ThreadService {
    async fn get_thread(
        &self,
        request: Request<GetThreadRequest>,
    ) -> Result<Response<GetThreadResponse>, Status> {
        let thread_id = parse_id("thread_id", &request.get_ref().thread_id)?;

        let thread = threads::get(&self.pool, thread_id).await?;

        Ok(Response::new(GetThreadResponse {
            thread: Some(thread.into()),
        }))
    }

    async fn cancel_thread(
        &self,
        request: Request<CancelThreadRequest>,
    ) -> Result<Response<CancelThreadResponse>, Status> {
        let thread_id = parse_id("thread_id", &request.get_ref().thread_id)?;

        let thread = threads::cancel(&self.pool, thread_id).await?;

        Ok(Response::new(CancelThreadResponse {
            thread: Some(thread.into()),
        }))
    }

    async fn release_thread(
        &self,
        request: Request<ReleaseThreadRequest>,
    ) -> Result<Response<ReleaseThreadResponse>, Status> {
        let request = request.into_inner();
        let thread_id = parse_id("thread_id", &request.thread_id)?;
        let interrupted_by = parse_id("interrupted_by", &request.interrupted_by)?;

        let thread = threads::release(&self.pool, thread_id, interrupted_by).await?;

        Ok(Response::new(ReleaseThreadResponse {
            thread: Some(thread.into()),
        }))
    }

    async fn delete_thread(
        &self,
        request: Request<DeleteThreadRequest>,
    ) -> Result<Response<DeleteThreadResponse>, Status> {
        let thread_id = parse_id("thread_id", &request.get_ref().thread_id)?;

        threads::delete(&self.pool, thread_id).await?;

        Ok(Response::new(DeleteThreadResponse {}))
    }
}
