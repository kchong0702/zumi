use sqlx::PgPool;
use tonic::{Request, Response, Status};

use crate::{
    db::signals::{self, Channel},
    domain::{CancelReason, Ending, RunId, RunStatus, Thread, ThreadId, ThreadStatus},
    proto::thread::v1::{
        CancelThreadRequest, CancelThreadResponse, DeleteThreadRequest, DeleteThreadResponse,
        GetThreadRequest, GetThreadResponse, ReleaseThreadRequest, ReleaseThreadResponse,
        thread_service_server,
    },
    repositories::{
        checkpoints, events,
        runs::{lock_unended_runs, request_stop},
        threads::{find, lock_thread, mark_deleted, purge},
    },
};

use super::{
    error::{ServiceError, parse_id},
    queue::{end, promote},
};

async fn get(pool: &PgPool, thread_id: ThreadId) -> Result<Thread, ServiceError> {
    let mut connection = pool.acquire().await?;

    find(&mut connection, thread_id)
        .await?
        .ok_or(ServiceError::ThreadNotFound)
}

async fn cancel(pool: &PgPool, thread_id: ThreadId) -> Result<Thread, ServiceError> {
    let mut transaction = pool.begin().await?;

    lock_thread(&mut transaction, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(ServiceError::ThreadNotFound)?;

    let (queued, active): (Vec<_>, Vec<_>) = lock_unended_runs(&mut transaction, thread_id)
        .await?
        .into_iter()
        .partition(|run| run.status == RunStatus::Queued);

    for run in queued.iter().chain(&active) {
        if run.status == RunStatus::Running {
            request_stop(&mut transaction, run.id, CancelReason::Requested).await?;
        } else {
            end(
                &mut transaction,
                run,
                Ending::cancelled(CancelReason::Requested),
            )
            .await?;
        }
    }

    let thread = find(&mut transaction, thread_id)
        .await?
        .ok_or(ServiceError::ThreadNotFound)?;

    transaction.commit().await?;

    Ok(thread)
}

async fn release(
    pool: &PgPool,
    thread_id: ThreadId,
    interrupted_by: RunId,
) -> Result<Thread, ServiceError> {
    let mut transaction = pool.begin().await?;

    let thread = lock_thread(&mut transaction, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(ServiceError::ThreadNotFound)?;

    if thread.status != ThreadStatus::Interrupted || thread.interrupted_by != Some(interrupted_by) {
        return Err(ServiceError::ThreadChanged {
            status: thread.status,
            interrupted_by: thread.interrupted_by,
        });
    }

    promote(&mut transaction, thread_id, None).await?;

    let thread = find(&mut transaction, thread_id)
        .await?
        .ok_or(ServiceError::ThreadNotFound)?;

    transaction.commit().await?;

    Ok(thread)
}

async fn delete(pool: &PgPool, thread_id: ThreadId) -> Result<(), ServiceError> {
    let mut transaction = pool.begin().await?;

    let Some(thread) = lock_thread(&mut transaction, thread_id).await? else {
        return Ok(());
    };

    if thread.status == ThreadStatus::Deleted {
        return Ok(());
    }

    let (queued, active): (Vec<_>, Vec<_>) = lock_unended_runs(&mut transaction, thread_id)
        .await?
        .into_iter()
        .partition(|run| run.status == RunStatus::Queued);

    for run in queued.iter().chain(&active) {
        end(
            &mut transaction,
            run,
            Ending::cancelled(CancelReason::Requested),
        )
        .await?;

        if run.status == RunStatus::Running {
            signals::notify(&mut transaction, Channel::Cancels, &run.id.to_string()).await?;
        }
    }

    events::delete_thread_events(&mut transaction, thread_id).await?;

    checkpoints::delete_thread_checkpoints(&mut transaction, thread_id).await?;

    mark_deleted(&mut transaction, thread_id).await?;

    purge(&mut transaction, &[thread_id]).await?;

    transaction.commit().await?;

    Ok(())
}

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

        let thread = get(&self.pool, thread_id).await?;

        Ok(Response::new(GetThreadResponse {
            thread: Some(thread.into()),
        }))
    }

    async fn cancel_thread(
        &self,
        request: Request<CancelThreadRequest>,
    ) -> Result<Response<CancelThreadResponse>, Status> {
        let thread_id = parse_id("thread_id", &request.get_ref().thread_id)?;

        let thread = cancel(&self.pool, thread_id).await?;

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

        let thread = release(&self.pool, thread_id, interrupted_by).await?;

        Ok(Response::new(ReleaseThreadResponse {
            thread: Some(thread.into()),
        }))
    }

    async fn delete_thread(
        &self,
        request: Request<DeleteThreadRequest>,
    ) -> Result<Response<DeleteThreadResponse>, Status> {
        let thread_id = parse_id("thread_id", &request.get_ref().thread_id)?;

        delete(&self.pool, thread_id).await?;

        Ok(Response::new(DeleteThreadResponse {}))
    }
}
