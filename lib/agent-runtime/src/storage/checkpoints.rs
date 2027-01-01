use std::collections::{HashMap, HashSet};

use serde_json::{Map, Value};
use sqlx::{PgConnection, PgPool, Postgres, Transaction};

use crate::{
    domain::{RunId, ThreadId, ThreadStatus},
    proto::checkpoint::v1::{
        Blob, ChannelHistory, CheckpointTuple, PendingWrite, PutCheckpoint, TypedValue,
    },
};

use super::{StorageError, threads::ensure_thread};

const PAGE_SIZE: i64 = 1024;

#[derive(Debug, Clone)]
pub(crate) struct CheckpointRow {
    thread_id: ThreadId,
    checkpoint_ns: String,
    checkpoint_id: String,
    parent_checkpoint_id: Option<String>,
    kind: String,
    checkpoint: Vec<u8>,
    channel_versions: Value,
    metadata: Value,
}

#[derive(Debug, Default)]
pub(crate) struct ListFilter {
    pub thread_id: Option<ThreadId>,
    pub checkpoint_ns: Option<String>,
    pub metadata: Option<Value>,
    pub before_checkpoint_id: Option<String>,
    pub limit: Option<i64>,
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

fn json_object(bytes: &[u8], invalid: &'static str) -> Result<Value, StorageError> {
    serde_json::from_slice::<Map<String, Value>>(bytes)
        .map(Value::Object)
        .map_err(|_| StorageError::InvalidArgument(invalid))
}

async fn share_unleased(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<ThreadStatus>, StorageError> {
    let thread = sqlx::query!(
        r#"
            SELECT t.status AS "status: ThreadStatus",
                (
                    SELECT r.id FROM runs r
                    WHERE r.thread_id = t.id AND r.status IN ('pending', 'running')
                ) AS "active_run_id: RunId"
            FROM threads t
            WHERE t.id = $1
            FOR SHARE OF t
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await?;

    match thread {
        Some(thread) if thread.status == ThreadStatus::Busy => Err(StorageError::ThreadNotIdle {
            status: thread.status,
            active_run_id: thread.active_run_id,
        }),
        thread => Ok(thread.map(|thread| thread.status)),
    }
}

pub(crate) async fn begin_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
) -> Result<Transaction<'static, Postgres>, StorageError> {
    let mut transaction = pool.begin().await?;

    ensure_thread(&mut transaction, thread_id).await?;

    if share_unleased(&mut transaction, thread_id).await? == Some(ThreadStatus::Deleted) {
        return Err(StorageError::ThreadNotFound);
    }

    Ok(transaction)
}

pub(crate) async fn resuming(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: RunId,
) -> Result<bool, sqlx::Error> {
    let writer = sqlx::query_scalar!(
        r#"
            SELECT run_id AS "run_id: RunId"
            FROM checkpoints
            WHERE thread_id = $1 AND checkpoint_ns = ''
            ORDER BY seq DESC
            LIMIT 1
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await?;

    Ok(writer.flatten() == Some(run_id))
}

pub(crate) async fn load(
    pool: &PgPool,
    row: CheckpointRow,
) -> Result<CheckpointTuple, sqlx::Error> {
    let blobs = sqlx::query!(
        r#"
            SELECT b.channel, b.version, b.type AS kind, b.blob
            FROM jsonb_each_text($3) AS v (channel, version)
            JOIN checkpoint_blobs b
                ON b.thread_id = $1 AND b.checkpoint_ns = $2
                AND b.channel = v.channel AND b.version = v.version
            ORDER BY b.channel
        "#,
        row.thread_id as ThreadId,
        row.checkpoint_ns,
        &row.channel_versions
    )
    .fetch_all(pool)
    .await?
    .into_iter()
    .map(|blob| Blob {
        channel: blob.channel,
        version: blob.version,
        r#type: blob.kind,
        value: blob.blob,
    })
    .collect();

    let pending_writes = sqlx::query!(
        r#"
            SELECT task_id, channel, type AS kind, blob
            FROM checkpoint_writes
            WHERE thread_id = $1 AND checkpoint_ns = $2 AND checkpoint_id = $3
            ORDER BY task_path, task_id, idx
        "#,
        row.thread_id as ThreadId,
        row.checkpoint_ns,
        row.checkpoint_id
    )
    .fetch_all(pool)
    .await?
    .into_iter()
    .map(|write| PendingWrite {
        task_id: write.task_id,
        channel: write.channel,
        r#type: write.kind,
        value: write.blob,
    })
    .collect();

    Ok(CheckpointTuple {
        thread_id: row.thread_id.to_string(),
        checkpoint_ns: row.checkpoint_ns,
        checkpoint_id: row.checkpoint_id,
        parent_checkpoint_id: row.parent_checkpoint_id,
        checkpoint: Some(TypedValue {
            r#type: row.kind,
            value: row.checkpoint,
        }),
        channel_versions: row.channel_versions.to_string().into_bytes(),
        metadata: row.metadata.to_string().into_bytes(),
        blobs,
        pending_writes,
    })
}

pub(crate) async fn get_tuple(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    checkpoint_id: Option<&str>,
) -> Result<Option<CheckpointTuple>, sqlx::Error> {
    let row = sqlx::query_as!(
        CheckpointRow,
        r#"
            SELECT thread_id AS "thread_id: ThreadId", checkpoint_ns, checkpoint_id,
                parent_checkpoint_id, type AS kind, checkpoint, channel_versions, metadata
            FROM checkpoints
            WHERE thread_id = $1 AND checkpoint_ns = $2
                AND ($3::text IS NULL OR checkpoint_id = $3)
            ORDER BY seq DESC
            LIMIT 1
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        checkpoint_id
    )
    .fetch_optional(pool)
    .await?;

    match row {
        Some(row) => Ok(Some(load(pool, row).await?)),
        None => Ok(None),
    }
}

pub(crate) async fn list(
    pool: &PgPool,
    filter: &ListFilter,
) -> Result<Vec<CheckpointRow>, sqlx::Error> {
    sqlx::query_as!(
        CheckpointRow,
        r#"
            SELECT thread_id AS "thread_id: ThreadId", checkpoint_ns, checkpoint_id,
                parent_checkpoint_id, type AS kind, checkpoint, channel_versions, metadata
            FROM checkpoints c
            WHERE ($1::uuid IS NULL OR c.thread_id = $1)
                AND ($2::text IS NULL OR c.checkpoint_ns = $2)
                AND ($3::jsonb IS NULL OR c.metadata @> $3)
                AND ($4::text IS NULL OR c.seq < (
                    SELECT min(b.seq) FROM checkpoints b
                    WHERE b.checkpoint_id = $4
                        AND ($1::uuid IS NULL OR b.thread_id = $1)
                        AND ($2::text IS NULL OR b.checkpoint_ns = $2)
                ))
            ORDER BY c.seq DESC
            LIMIT $5
        "#,
        filter.thread_id as Option<ThreadId>,
        filter.checkpoint_ns,
        filter.metadata,
        filter.before_checkpoint_id,
        filter.limit
    )
    .fetch_all(pool)
    .await
}

pub(crate) async fn put_checkpoint(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: Option<RunId>,
    checkpoint: &PutCheckpoint,
) -> Result<(), StorageError> {
    if checkpoint.checkpoint_id.is_empty() {
        return Err(StorageError::InvalidArgument(
            "checkpoint_id must not be empty",
        ));
    }

    let value = checkpoint
        .checkpoint
        .as_ref()
        .ok_or(StorageError::InvalidArgument("checkpoint is missing"))?;
    let channel_versions = json_object(
        &checkpoint.channel_versions,
        "channel_versions must be a JSON object",
    )?;
    let metadata = json_object(&checkpoint.metadata, "metadata must be a JSON object")?;

    let channels: Vec<&str> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.channel.as_str())
        .collect();
    let versions: Vec<&str> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.version.as_str())
        .collect();
    let types: Vec<&str> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.r#type.as_str())
        .collect();
    let blobs: Vec<Option<&[u8]>> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.value.as_deref())
        .collect();

    sqlx::query!(
        r#"
            INSERT INTO checkpoint_blobs (thread_id, checkpoint_ns, channel, version, type, blob)
            SELECT $1, $2, b.channel, b.version, b.type, b.blob
            FROM unnest($3::text[], $4::text[], $5::text[], $6::bytea[])
                AS b (channel, version, type, blob)
            ON CONFLICT (thread_id, checkpoint_ns, channel, version) DO NOTHING
        "#,
        thread_id as ThreadId,
        checkpoint.checkpoint_ns,
        &channels as &[&str],
        &versions as &[&str],
        &types as &[&str],
        &blobs as &[Option<&[u8]>]
    )
    .execute(&mut *connection)
    .await?;

    sqlx::query!(
        r#"
            INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                run_id, type, checkpoint, channel_versions, metadata)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id) DO UPDATE
            SET run_id = EXCLUDED.run_id,
                type = EXCLUDED.type,
                checkpoint = EXCLUDED.checkpoint,
                channel_versions = EXCLUDED.channel_versions,
                metadata = EXCLUDED.metadata
        "#,
        thread_id as ThreadId,
        checkpoint.checkpoint_ns,
        checkpoint.checkpoint_id,
        checkpoint.parent_checkpoint_id,
        run_id as Option<RunId>,
        value.r#type,
        value.value,
        channel_versions,
        metadata
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn delete_thread_checkpoints(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "DELETE FROM checkpoint_writes WHERE thread_id = $1",
        thread_id as ThreadId
    )
    .execute(&mut *connection)
    .await?;

    sqlx::query!(
        "DELETE FROM checkpoint_blobs WHERE thread_id = $1",
        thread_id as ThreadId
    )
    .execute(&mut *connection)
    .await?;

    sqlx::query!(
        "DELETE FROM checkpoints WHERE thread_id = $1",
        thread_id as ThreadId
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn put_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint: &PutCheckpoint,
) -> Result<(), StorageError> {
    let mut transaction = begin_unleased(pool, thread_id).await?;

    put_checkpoint(&mut transaction, thread_id, None, checkpoint).await?;

    transaction.commit().await?;

    Ok(())
}

pub(crate) async fn delete_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
) -> Result<(), StorageError> {
    let mut transaction = pool.begin().await?;

    share_unleased(&mut transaction, thread_id).await?;
    delete_thread_checkpoints(&mut transaction, thread_id).await?;

    transaction.commit().await?;

    Ok(())
}

async fn target(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    checkpoint_id: Option<&str>,
) -> Result<Option<(String, i64)>, sqlx::Error> {
    let target = sqlx::query!(
        r#"
            SELECT checkpoint_id, seq
            FROM checkpoints
            WHERE thread_id = $1 AND checkpoint_ns = $2
                AND ($3::text IS NULL OR checkpoint_id = $3)
            ORDER BY seq DESC
            LIMIT 1
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        checkpoint_id
    )
    .fetch_optional(pool)
    .await?;

    Ok(target.map(|target| (target.checkpoint_id, target.seq)))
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
        let page = sqlx::query!(
            r#"
                SELECT c.checkpoint_id, c.parent_checkpoint_id, c.seq,
                    ch.channel AS "channel!", c.channel_versions ->> ch.channel AS version,
                    EXISTS (
                        SELECT 1 FROM checkpoint_blobs b
                        WHERE b.thread_id = $1 AND b.checkpoint_ns = $2
                            AND b.channel = ch.channel
                            AND b.version = c.channel_versions ->> ch.channel
                            AND b.type <> 'empty'
                    ) AS "seeded!"
                FROM (
                    SELECT checkpoint_id, parent_checkpoint_id, seq, channel_versions
                    FROM checkpoints
                    WHERE thread_id = $1 AND checkpoint_ns = $2 AND seq <= $3
                    ORDER BY seq DESC
                    LIMIT $4
                ) AS c
                CROSS JOIN unnest($5::text[]) AS ch (channel)
                ORDER BY c.seq DESC
            "#,
            thread_id as ThreadId,
            checkpoint_ns,
            cursor,
            PAGE_SIZE,
            channels
        )
        .fetch_all(pool)
        .await?;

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

async fn load_writes(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    walks: &HashMap<String, Walk>,
) -> Result<HashMap<(String, String), Vec<PendingWrite>>, sqlx::Error> {
    let (write_channels, write_checkpoints): (Vec<&str>, Vec<&str>) = walks
        .iter()
        .flat_map(|(channel, walk)| {
            walk.chain
                .iter()
                .map(move |checkpoint_id| (channel.as_str(), checkpoint_id.as_str()))
        })
        .unzip();

    let mut writes = sqlx::query!(
        r#"
            SELECT w.checkpoint_id, w.channel, w.type AS kind, w.blob, w.task_id, w.task_path,
                w.idx
            FROM checkpoint_writes w
            JOIN unnest($3::text[], $4::text[]) AS p (channel, checkpoint_id)
                ON w.channel = p.channel AND w.checkpoint_id = p.checkpoint_id
            WHERE w.thread_id = $1 AND w.checkpoint_ns = $2
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        &write_channels as &[&str],
        &write_checkpoints as &[&str]
    )
    .fetch_all(pool)
    .await?;

    writes
        .sort_by(|a, b| (&a.task_path, &a.task_id, a.idx).cmp(&(&b.task_path, &b.task_id, b.idx)));

    let mut writes_at: HashMap<(String, String), Vec<PendingWrite>> = HashMap::new();

    for write in writes {
        writes_at
            .entry((write.channel.clone(), write.checkpoint_id))
            .or_default()
            .push(PendingWrite {
                task_id: write.task_id,
                channel: write.channel,
                r#type: write.kind,
                value: write.blob,
            });
    }

    Ok(writes_at)
}

async fn load_seeds(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    walks: &HashMap<String, Walk>,
) -> Result<HashMap<(String, String), TypedValue>, sqlx::Error> {
    let (seed_channels, seed_versions): (Vec<&str>, Vec<&str>) = walks
        .iter()
        .filter_map(|(channel, walk)| {
            walk.seed_version
                .as_deref()
                .map(|version| (channel.as_str(), version))
        })
        .unzip();

    Ok(sqlx::query!(
        r#"
            SELECT b.channel, b.version, b.type AS kind, b.blob
            FROM checkpoint_blobs b
            JOIN unnest($3::text[], $4::text[]) AS p (channel, version)
                ON b.channel = p.channel AND b.version = p.version
            WHERE b.thread_id = $1 AND b.checkpoint_ns = $2 AND b.type <> 'empty'
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        &seed_channels as &[&str],
        &seed_versions as &[&str]
    )
    .fetch_all(pool)
    .await?
    .into_iter()
    .map(|seed| {
        (
            (seed.channel, seed.version),
            TypedValue {
                r#type: seed.kind,
                value: seed.blob.unwrap_or_default(),
            },
        )
    })
    .collect())
}

pub(crate) async fn history(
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

    let mut writes_at = load_writes(pool, thread_id, checkpoint_ns, &walks).await?;
    let seeds = load_seeds(pool, thread_id, checkpoint_ns, &walks).await?;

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
