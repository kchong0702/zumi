use std::{
    collections::{HashMap, HashSet},
    pin::Pin,
};

use serde_json::{Map, Value};
use sqlx::{PgConnection, PgPool, Postgres, Transaction};
use tokio_stream::{Stream, StreamExt, iter};
use tonic::{Request, Response, Status};

use crate::{
    domain::{ThreadId, ThreadStatus},
    proto::checkpoint::v1::{
        ChannelHistory, DeleteThreadCheckpointsRequest, DeleteThreadCheckpointsResponse,
        GetCheckpointTupleRequest, GetCheckpointTupleResponse, GetDeltaChannelHistoryRequest,
        GetDeltaChannelHistoryResponse, ListCheckpointsRequest, ListCheckpointsResponse,
        PutCheckpoint, PutCheckpointRequest, PutCheckpointResponse, PutWrites, PutWritesRequest,
        PutWritesResponse, checkpoint_service_server,
    },
    repositories::{
        checkpoints::{
            self, ListFilter, NewCheckpoint, PAGE_SIZE, delete_thread_checkpoints, load_seeds,
            load_writes, put_checkpoint, target, walk_page,
        },
        threads::{ensure_thread, lock_thread_shared},
        writes::put_writes,
    },
};

use super::error::{ServiceError, parse_id};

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

#[derive(Debug, Default)]
enum Position {
    #[default]
    Unstarted,
    At(String),
    Finished,
}

#[derive(Debug, Default)]
struct Walk {
    versions: HashMap<String, Option<String>>,
    seeded: HashSet<String>,
    chain: Vec<String>,
    position: Position,
    seed_version: Option<String>,
}

impl Walk {
    fn advance(&mut self, target: &str, parents: &HashMap<String, Option<String>>) {
        let mut next = match std::mem::take(&mut self.position) {
            Position::Finished => {
                self.position = Position::Finished;
                return;
            }
            Position::At(checkpoint_id) => Some(checkpoint_id),
            Position::Unstarted => match parents.get(target) {
                Some(parent) => parent.clone(),
                None => return,
            },
        };

        while let Some(checkpoint_id) = next.take() {
            let Some(parent) = parents.get(&checkpoint_id) else {
                self.position = Position::At(checkpoint_id);
                return;
            };

            if self.seeded.contains(&checkpoint_id) {
                self.seed_version = self.versions.get(&checkpoint_id).cloned().flatten();
                self.chain.push(checkpoint_id);
                break;
            }

            self.chain.push(checkpoint_id);
            next.clone_from(parent);
        }

        self.position = Position::Finished;
    }

    fn finished(&self) -> bool {
        matches!(self.position, Position::Finished)
    }
}

fn json_object(bytes: &[u8], invalid: &'static str) -> Result<Value, ServiceError> {
    serde_json::from_slice::<Map<String, Value>>(bytes)
        .map(Value::Object)
        .map_err(|_| ServiceError::InvalidArgument(invalid))
}

pub(crate) fn new_checkpoint(
    checkpoint: &PutCheckpoint,
) -> Result<NewCheckpoint<'_>, ServiceError> {
    if checkpoint.checkpoint_id.is_empty() {
        return Err(ServiceError::InvalidArgument(
            "checkpoint_id must not be empty",
        ));
    }

    let value = checkpoint
        .checkpoint
        .as_ref()
        .ok_or(ServiceError::InvalidArgument("checkpoint is missing"))?;
    let channel_versions = json_object(
        &checkpoint.channel_versions,
        "channel_versions must be a JSON object",
    )?;
    let metadata = json_object(&checkpoint.metadata, "metadata must be a JSON object")?;

    Ok(NewCheckpoint {
        checkpoint_ns: &checkpoint.checkpoint_ns,
        checkpoint_id: &checkpoint.checkpoint_id,
        parent_checkpoint_id: checkpoint.parent_checkpoint_id.as_deref(),
        checkpoint: value,
        channel_versions,
        metadata,
        blobs: &checkpoint.blobs,
    })
}

pub(crate) fn validate_writes(writes: &PutWrites) -> Result<(), ServiceError> {
    if writes.checkpoint_id.is_empty() || writes.task_id.is_empty() {
        return Err(ServiceError::InvalidArgument(
            "checkpoint_id and task_id must not be empty",
        ));
    }

    Ok(())
}

async fn share_unleased(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<ThreadStatus>, ServiceError> {
    let thread = lock_thread_shared(connection, thread_id).await?;

    match thread {
        Some(thread) if thread.status == ThreadStatus::Busy => Err(ServiceError::ThreadNotIdle {
            status: thread.status,
            active_run_id: thread.active_run_id,
        }),
        thread => Ok(thread.map(|thread| thread.status)),
    }
}

async fn begin_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
) -> Result<Transaction<'static, Postgres>, ServiceError> {
    let mut transaction = pool.begin().await?;

    ensure_thread(&mut transaction, thread_id).await?;

    if share_unleased(&mut transaction, thread_id).await? == Some(ThreadStatus::Deleted) {
        return Err(ServiceError::ThreadNotFound);
    }

    Ok(transaction)
}

async fn put_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint: &PutCheckpoint,
) -> Result<(), ServiceError> {
    let mut transaction = begin_unleased(pool, thread_id).await?;

    put_checkpoint(
        &mut transaction,
        thread_id,
        None,
        &new_checkpoint(checkpoint)?,
    )
    .await?;

    transaction.commit().await?;

    Ok(())
}

async fn put_writes_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
    writes: &PutWrites,
) -> Result<(), ServiceError> {
    let mut transaction = begin_unleased(pool, thread_id).await?;

    validate_writes(writes)?;
    put_writes(&mut transaction, thread_id, writes).await?;

    transaction.commit().await?;

    Ok(())
}

async fn delete_unleased(pool: &PgPool, thread_id: ThreadId) -> Result<(), ServiceError> {
    let mut transaction = pool.begin().await?;

    share_unleased(&mut transaction, thread_id).await?;
    delete_thread_checkpoints(&mut transaction, thread_id).await?;

    transaction.commit().await?;

    Ok(())
}

async fn walk(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    (target, target_seq): (&str, i64),
    channels: &[String],
) -> Result<HashMap<String, Walk>, sqlx::Error> {
    let mut walks: HashMap<String, Walk> = channels
        .iter()
        .map(|channel| (channel.clone(), Walk::default()))
        .collect();
    let mut parents = HashMap::new();
    let mut cursor = target_seq;

    loop {
        let page = walk_page(pool, thread_id, checkpoint_ns, cursor, channels).await?;

        let mut oldest = None;
        let mut checkpoints = 0;

        for row in page {
            if parents
                .insert(row.checkpoint_id.clone(), row.parent_checkpoint_id)
                .is_none()
            {
                checkpoints += 1;
            }

            if let Some(walk) = walks.get_mut(&row.channel) {
                if row.seeded {
                    walk.seeded.insert(row.checkpoint_id.clone());
                }

                walk.versions.insert(row.checkpoint_id, row.version);
            }

            oldest = Some(row.seq);
        }

        for walk in walks.values_mut() {
            walk.advance(target, &parents);
        }

        match oldest {
            Some(seq) if checkpoints == PAGE_SIZE && !walks.values().all(Walk::finished) => {
                cursor = seq - 1;
            }
            _ => return Ok(walks),
        }
    }
}

async fn history(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    checkpoint_id: Option<&str>,
    channels: &[String],
) -> Result<HashMap<String, ChannelHistory>, sqlx::Error> {
    let Some((target_id, target_seq)) =
        target(pool, thread_id, checkpoint_ns, checkpoint_id).await?
    else {
        return Ok(channels
            .iter()
            .map(|channel| (channel.clone(), ChannelHistory::default()))
            .collect());
    };

    let walks = walk(
        pool,
        thread_id,
        checkpoint_ns,
        (&target_id, target_seq),
        channels,
    )
    .await?;

    let chains: Vec<(&str, &str)> = walks
        .iter()
        .flat_map(|(channel, walk)| {
            walk.chain
                .iter()
                .map(move |checkpoint_id| (channel.as_str(), checkpoint_id.as_str()))
        })
        .collect();
    let seed_versions: Vec<(&str, &str)> = walks
        .iter()
        .filter_map(|(channel, walk)| {
            walk.seed_version
                .as_deref()
                .map(|version| (channel.as_str(), version))
        })
        .collect();

    let mut writes_at = load_writes(pool, thread_id, checkpoint_ns, &chains).await?;
    let seeds = load_seeds(pool, thread_id, checkpoint_ns, &seed_versions).await?;

    Ok(walks
        .into_iter()
        .map(|(channel, walk)| {
            let seed = walk
                .seed_version
                .and_then(|version| seeds.get(&(channel.clone(), version)).cloned());

            let writes = walk
                .chain
                .iter()
                .rev()
                .flat_map(|checkpoint_id| {
                    writes_at
                        .remove(&(channel.clone(), checkpoint_id.clone()))
                        .unwrap_or_default()
                })
                .collect();

            (channel, ChannelHistory { seed, writes })
        })
        .collect())
}

pub struct CheckpointService {
    pool: PgPool,
}

impl CheckpointService {
    #[must_use]
    pub fn new(pool: PgPool) -> Self {
        Self { pool }
    }
}

#[tonic::async_trait]
impl checkpoint_service_server::CheckpointService for CheckpointService {
    type ListCheckpointsStream =
        Pin<Box<dyn Stream<Item = Result<ListCheckpointsResponse, Status>> + Send>>;

    async fn get_checkpoint_tuple(
        &self,
        request: Request<GetCheckpointTupleRequest>,
    ) -> Result<Response<GetCheckpointTupleResponse>, Status> {
        let request = request.into_inner();
        let thread_id = parse_id("thread_id", &request.thread_id)?;

        let tuple = checkpoints::get_tuple(
            &self.pool,
            thread_id,
            &request.checkpoint_ns,
            request.checkpoint_id.as_deref(),
        )
        .await
        .map_err(ServiceError::from)?;

        Ok(Response::new(GetCheckpointTupleResponse { tuple }))
    }

    async fn list_checkpoints(
        &self,
        request: Request<ListCheckpointsRequest>,
    ) -> Result<Response<Self::ListCheckpointsStream>, Status> {
        let filter = list_filter(request.into_inner())?;

        let rows = checkpoints::list(&self.pool, &filter)
            .await
            .map_err(ServiceError::from)?;

        let pool = self.pool.clone();
        let tuples = iter(rows).then(move |row| {
            let pool = pool.clone();

            async move {
                checkpoints::load(&pool, row)
                    .await
                    .map(|tuple| ListCheckpointsResponse { tuple: Some(tuple) })
                    .map_err(|error| ServiceError::from(error).into())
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

        let channels = history(
            &self.pool,
            thread_id,
            &request.checkpoint_ns,
            request.checkpoint_id.as_deref(),
            &request.channels,
        )
        .await
        .map_err(ServiceError::from)?;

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

        put_unleased(&self.pool, thread_id, &checkpoint).await?;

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

        put_writes_unleased(&self.pool, thread_id, &writes).await?;

        Ok(Response::new(PutWritesResponse {}))
    }

    async fn delete_thread_checkpoints(
        &self,
        request: Request<DeleteThreadCheckpointsRequest>,
    ) -> Result<Response<DeleteThreadCheckpointsResponse>, Status> {
        let thread_id: ThreadId = parse_id("thread_id", &request.get_ref().thread_id)?;

        delete_unleased(&self.pool, thread_id).await?;

        Ok(Response::new(DeleteThreadCheckpointsResponse {}))
    }
}
