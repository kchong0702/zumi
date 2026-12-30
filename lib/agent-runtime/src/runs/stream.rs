use std::time::Duration;

use sqlx::PgPool;
use tokio::{sync::mpsc::Sender, time::sleep};
use tonic::Status;

use crate::{
    domain::{RunId, RunStatus},
    proto::{
        self, StoredEvent, StreamRunResponse,
        stream_run_response::{self, End},
    },
    signals::{self, Channel},
};

use super::{RunsService, error::RunsError, list::find};

const EVENTS_PER_READ: u16 = 1000;

type Outbound = Sender<Result<StreamRunResponse, Status>>;

struct Row {
    status: RunStatus,
    attempt: i32,
    last_event_id: i64,
    pruned: bool,
}

async fn read_row(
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

async fn read_events(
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

async fn send(outbound: &Outbound, frame: stream_run_response::Frame) -> bool {
    outbound
        .send(Ok(StreamRunResponse { frame: Some(frame) }))
        .await
        .is_ok()
}

async fn follow_run(
    service: &RunsService,
    run_id: RunId,
    after_event_id: i64,
    outbound: &Outbound,
) -> Result<(), RunsError> {
    let mut receiver = service.signals.subscribe();
    let payload = run_id.to_string();
    let mut after = after_event_id;
    let mut shown = None;

    loop {
        let row = read_row(&service.pool, run_id, service.streams.events_retention)
            .await?
            .ok_or(RunsError::RunNotFound)?;

        if shown != Some((row.status, row.attempt)) {
            shown = Some((row.status, row.attempt));

            let status = stream_run_response::Status {
                status: proto::RunStatus::from(row.status).into(),
                attempt: row.attempt,
                last_event_id: row.last_event_id,
            };

            if !send(outbound, stream_run_response::Frame::Status(status)).await {
                return Ok(());
            }
        }

        loop {
            let events = read_events(&service.pool, run_id, after).await?;
            let more = events.len() == usize::from(EVENTS_PER_READ);

            for event in events {
                after = event.id;

                if !send(outbound, stream_run_response::Frame::Event(event)).await {
                    return Ok(());
                }
            }

            if !more {
                break;
            }
        }

        if row.status.is_ended() {
            let mut connection = service.pool.acquire().await?;
            let run = find(&mut connection, run_id)
                .await?
                .ok_or(RunsError::RunNotFound)?;

            let end = End {
                run: Some(run.into()),
                events_pruned: row.pruned,
            };

            send(outbound, stream_run_response::Frame::End(end)).await;

            return Ok(());
        }

        tokio::select! {
            () = signals::next(&mut receiver, Channel::Events, |id| id == payload) => {}
            () = sleep(service.streams.poll_interval) => {}
            () = outbound.closed() => return Ok(()),
            () = service.stopping.cancelled() => return Err(RunsError::Stopping),
        }
    }
}

pub(crate) async fn follow(
    service: RunsService,
    run_id: RunId,
    after_event_id: i64,
    outbound: Outbound,
) {
    if let Err(error) = follow_run(&service, run_id, after_event_id, &outbound).await {
        outbound.send(Err(error.into())).await.ok();
    }
}
