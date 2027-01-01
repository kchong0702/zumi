use std::time::Duration;

use sqlx::{PgConnection, PgPool};
use time::OffsetDateTime;

use crate::{
    domain::{Lease, RunId, RunStatus, ThreadId},
    proto::{
        checkpoint::v1::{PutCheckpoint, PutWrites},
        run::v1::{Event, StoredEvent},
    },
    signals::{self, Channel},
};

use super::{StorageError, checkpoints::put_checkpoint, runs::fence, writes::put_writes};

pub(crate) const EVENTS_PER_READ: u16 = 1000;

const EVENTS_PRUNED_PER_STATEMENT: i64 = 10_000;

pub(crate) struct Row {
    pub status: RunStatus,
    pub attempt: i32,
    pub last_event_id: i64,
    pub pruned: bool,
}

pub(crate) enum Save<'a> {
    Events,
    Checkpoint(&'a PutCheckpoint),
    Writes(&'a PutWrites),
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

pub(crate) async fn save(
    pool: &PgPool,
    lease: Lease,
    thread_id: ThreadId,
    events: &[Event],
    save: Save<'_>,
) -> Result<bool, StorageError> {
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

pub(crate) async fn read_row(
    pool: &PgPool,
    run_id: RunId,
    retention: Duration,
) -> Result<Option<Row>, sqlx::Error> {
    sqlx::query_as!(
        Row,
        r#"
            SELECT r.status AS "status: RunStatus", r.attempt,
                coalesce((SELECT max(e.id) FROM run_events e WHERE e.run_id = r.id), 0)
                    AS "last_event_id!",
                coalesce(r.ended_at < now() - make_interval(secs => $2), false) AS "pruned!"
            FROM runs r
            JOIN threads t ON t.id = r.thread_id
            WHERE r.id = $1 AND t.status <> 'deleted'
        "#,
        run_id as RunId,
        retention.as_secs_f64()
    )
    .fetch_optional(pool)
    .await
}

pub(crate) async fn read_events(
    pool: &PgPool,
    run_id: RunId,
    after: i64,
) -> Result<Vec<StoredEvent>, sqlx::Error> {
    let events = sqlx::query!(
        r#"
            SELECT id, attempt, type AS kind, payload
            FROM run_events
            WHERE run_id = $1 AND id > $2
            ORDER BY id
            LIMIT $3
        "#,
        run_id as RunId,
        after,
        i64::from(EVENTS_PER_READ)
    )
    .fetch_all(pool)
    .await?;

    Ok(events
        .into_iter()
        .map(|event| StoredEvent {
            id: event.id,
            attempt: event.attempt,
            r#type: event.kind,
            payload: event.payload,
        })
        .collect())
}

pub(crate) async fn delete_thread_events(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "DELETE FROM run_events WHERE run_id IN (SELECT id FROM runs WHERE thread_id = $1)",
        thread_id as ThreadId
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn prune_events(
    pool: &PgPool,
    retention: Duration,
    pruned_before: Option<OffsetDateTime>,
) -> Result<OffsetDateTime, sqlx::Error> {
    let cutoff = sqlx::query_scalar!(
        r#"SELECT now() - make_interval(secs => $1) AS "cutoff!""#,
        retention.as_secs_f64()
    )
    .fetch_one(pool)
    .await?;

    loop {
        let pruned = sqlx::query!(
            r#"
                DELETE FROM run_events
                WHERE id IN (
                    SELECT e.id
                    FROM runs r
                    JOIN run_events e ON e.run_id = r.id
                    WHERE r.ended_at >= coalesce($1::timestamptz, '-infinity') AND r.ended_at < $2
                    LIMIT $3
                )
            "#,
            pruned_before,
            cutoff,
            EVENTS_PRUNED_PER_STATEMENT
        )
        .execute(pool)
        .await?
        .rows_affected();

        if pruned < EVENTS_PRUNED_PER_STATEMENT.unsigned_abs() {
            return Ok(cutoff);
        }
    }
}
