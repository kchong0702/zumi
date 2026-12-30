mod delete;
mod error;

use sqlx::{PgConnection, PgPool};
use tonic::{Request, Response, Status};

use crate::{
    domain::{CancelReason, RunId, RunStatus, Thread, ThreadId, ThreadStatus},
    proto::{
        CancelThreadRequest, CancelThreadResponse, DeleteThreadRequest, DeleteThreadResponse,
        GetThreadRequest, GetThreadResponse, ReleaseThreadRequest, ReleaseThreadResponse, parse_id,
        thread_service_server,
    },
    runs::{Ending, end, lock_thread, lock_unended_runs, promote, request_stop},
};

pub use error::ThreadsError;

pub(crate) use delete::purge;

async fn find(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<Thread>, sqlx::Error> {
    sqlx::query_as!(
        Thread,
        r#"
            SELECT t.id AS "id: ThreadId", t.status AS "status: ThreadStatus",
                t.interrupted_by AS "interrupted_by: RunId",
                (
                    SELECT r.id FROM runs r
                    WHERE r.thread_id = t.id AND r.status IN ('pending', 'running')
                ) AS "active_run_id: RunId"
            FROM threads t
            WHERE t.id = $1 AND t.status <> 'deleted'
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await
}

async fn get(pool: &PgPool, thread_id: ThreadId) -> Result<Thread, ThreadsError> {
    let mut connection = pool.acquire().await?;

    find(&mut connection, thread_id)
        .await?
        .ok_or(ThreadsError::ThreadNotFound)
}

async fn cancel(pool: &PgPool, thread_id: ThreadId) -> Result<Thread, ThreadsError> {
    let mut transaction = pool.begin().await?;

    lock_thread(&mut transaction, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(ThreadsError::ThreadNotFound)?;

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
        .ok_or(ThreadsError::ThreadNotFound)?;

    transaction.commit().await?;

    Ok(thread)
}

async fn release(
    pool: &PgPool,
    thread_id: ThreadId,
    interrupted_by: RunId,
) -> Result<Thread, ThreadsError> {
    let mut transaction = pool.begin().await?;

    let thread = lock_thread(&mut transaction, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(ThreadsError::ThreadNotFound)?;

    if thread.status != ThreadStatus::Interrupted || thread.interrupted_by != Some(interrupted_by) {
        return Err(ThreadsError::ThreadChanged {
            status: thread.status,
            interrupted_by: thread.interrupted_by,
        });
    }

    promote(&mut transaction, thread_id, None).await?;

    let thread = find(&mut transaction, thread_id)
        .await?
        .ok_or(ThreadsError::ThreadNotFound)?;

    transaction.commit().await?;

    Ok(thread)
}

pub struct ThreadsService {
    pool: PgPool,
}

impl ThreadsService {
    #[must_use]
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }
}

#[tonic::async_trait]
impl thread_service_server::ThreadService for ThreadsService {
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

        delete::delete(&self.pool, thread_id).await?;

        Ok(Response::new(DeleteThreadResponse {}))
    }
}
