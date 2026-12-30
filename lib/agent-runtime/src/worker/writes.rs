use std::time::Duration;

use sqlx::{PgConnection, PgPool};
use tokio::time::Instant;

use crate::{
    checkpoints::{put_checkpoint, put_writes},
    config::Streams,
    domain::{CancelReason, Lease, RunId, ThreadId},
    proto::{Event, PutCheckpoint, PutWrites},
    signals::{self, Channel},
};

use super::error::WorkerError;

#[derive(Debug, Default)]
pub(crate) struct Batch {
    events: Vec<Event>,
    bytes: usize,
    since: Option<Instant>,
}

impl Batch {
    pub(crate) fn push(&mut self, events: Vec<Event>) {
        self.bytes += events
            .iter()
            .map(|event| event.r#type.len() + event.payload.len())
            .sum::<usize>();
        self.since.get_or_insert_with(Instant::now);
        self.events.extend(events);
    }

    pub(crate) fn is_full(&self, streams: &Streams) -> bool {
        self.events.len() >= streams.batch_size || self.bytes >= streams.batch_bytes
    }

    pub(crate) fn due(&self, linger: Duration) -> Option<Instant> {
        self.since.map(|since| since + linger)
    }

    pub(crate) fn take(&mut self) -> Vec<Event> {
        self.bytes = 0;
        self.since = None;

        std::mem::take(&mut self.events)
    }
}

pub(crate) async fn fence(
    connection: &mut PgConnection,
    lease: Lease,
) -> Result<Option<Option<CancelReason>>, sqlx::Error> {
    sqlx::query_scalar!(
        r#"
            SELECT cancel_reason AS "cancel_reason: CancelReason"
            FROM runs
            WHERE id = $1 AND attempt = $2 AND status = 'running'
            FOR SHARE
        "#,
        lease.run_id as RunId,
        lease.attempt
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn insert_events(
    connection: &mut PgConnection,
    lease: Lease,
    events: &[Event],
) -> Result<(), sqlx::Error> {
    if events.is_empty() {
        return Ok(());
    }

    let types: Vec<&str> = events.iter().map(|event| event.r#type.as_str()).collect();
    let payloads: Vec<&[u8]> = events
        .iter()
        .map(|event| event.payload.as_slice())
        .collect();

    sqlx::query!(
        r#"
            INSERT INTO run_events (run_id, attempt, type, payload)
            SELECT $1, $2, e.type, e.payload
            FROM unnest($3::text[], $4::bytea[]) WITH ORDINALITY AS e (type, payload, n)
            ORDER BY e.n
        "#,
        lease.run_id as RunId,
        lease.attempt,
        &types as &[&str],
        &payloads as &[&[u8]]
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Events, &lease.run_id.to_string()).await
}

pub(crate) enum Save<'a> {
    Events,
    Checkpoint(&'a PutCheckpoint),
    Writes(&'a PutWrites),
}

pub(crate) async fn save(
    pool: &PgPool,
    lease: Lease,
    thread_id: ThreadId,
    events: &[Event],
    save: Save<'_>,
) -> Result<bool, WorkerError> {
    let mut transaction = pool.begin().await?;

    if fence(&mut transaction, lease).await?.is_none() {
        return Ok(false);
    }

    insert_events(&mut transaction, lease, events).await?;

    match save {
        Save::Events => {}
        Save::Checkpoint(checkpoint) => {
            put_checkpoint(&mut transaction, thread_id, Some(lease.run_id), checkpoint).await?;
        }
        Save::Writes(writes) => put_writes(&mut transaction, thread_id, writes).await?,
    }

    transaction.commit().await?;

    Ok(true)
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use crate::{config::Streams, proto::Event};

    use super::Batch;

    fn streams() -> Streams {
        Streams {
            poll_interval: Duration::from_secs(1),
            batch_size: 3,
            batch_bytes: 10,
            batch_linger: Duration::from_millis(50),
            events_retention: Duration::from_hours(1),
        }
    }

    fn event(payload: &str) -> Event {
        Event {
            r#type: "t".to_owned(),
            payload: payload.as_bytes().to_vec(),
        }
    }

    #[test]
    fn a_batch_is_full_at_its_size_or_its_bytes() {
        for (events, full) in [
            (vec![event("a")], false),
            (vec![event("a"), event("b"), event("c")], true),
            (vec![event("123456789")], true),
        ] {
            let mut batch = Batch::default();
            batch.push(events);

            assert_eq!(batch.is_full(&streams()), full);
        }
    }

    #[test]
    fn a_batch_lingers_from_its_first_event_until_taken() {
        let mut batch = Batch::default();

        assert_eq!(batch.due(Duration::from_millis(50)), None);

        batch.push(vec![event("a")]);
        let due = batch.due(Duration::from_millis(50));
        batch.push(vec![event("b")]);

        assert!(due.is_some());
        assert_eq!(batch.due(Duration::from_millis(50)), due);
        assert_eq!(batch.take().len(), 2);
        assert_eq!(batch.due(Duration::from_millis(50)), None);
        assert!(!batch.is_full(&streams()));
    }
}
