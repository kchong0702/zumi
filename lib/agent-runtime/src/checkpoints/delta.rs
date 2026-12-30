use std::collections::{HashMap, HashSet};

use sqlx::PgPool;

use crate::{
    domain::ThreadId,
    proto::{ChannelHistory, PendingWrite, TypedValue},
};

const PAGE_SIZE: i64 = 1024;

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
