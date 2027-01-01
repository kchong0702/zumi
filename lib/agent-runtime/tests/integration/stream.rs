use std::time::Duration;

use agent_runtime::proto::run::v1::{
    CancelRunRequest, MultitaskStrategy, RunStatus, StoredEvent, StreamRunRequest,
    StreamRunResponse, stream_run_response,
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::time::timeout;
use tonic::{Code, Streaming};

use crate::common::{Lessee, Runtime, WAIT, id, new_run, reason};

async fn next(stream: &mut Streaming<StreamRunResponse>) -> stream_run_response::Frame {
    timeout(WAIT, stream.message())
        .await
        .expect("no stream frame arrived in time")
        .unwrap()
        .expect("the stream ended")
        .frame
        .unwrap()
}

fn status(frame: &stream_run_response::Frame) -> Option<(RunStatus, i32)> {
    match frame {
        stream_run_response::Frame::Status(status) => Some((status.status(), status.attempt)),
        _ => None,
    }
}

fn payloads(frames: &[stream_run_response::Frame]) -> Vec<String> {
    frames
        .iter()
        .filter_map(|frame| match frame {
            stream_run_response::Frame::Event(event) => {
                Some(String::from_utf8(event.payload.clone()).unwrap())
            }
            _ => None,
        })
        .collect()
}

async fn finished_run(runtime: &Runtime, events: &[&str]) -> (String, Vec<StoredEvent>) {
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(runtime).await;
    worker.acquired().await;
    worker.send_events(events).await;
    worker.finish(RunStatus::Success).await;

    let stored = runtime
        .stream_to_end(&created.run_id, 0)
        .await
        .into_iter()
        .filter_map(|frame| match frame {
            stream_run_response::Frame::Event(event) => Some(event),
            _ => None,
        })
        .collect();

    (created.run_id, stored)
}

#[sqlx::test(migrations = false)]
async fn a_stream_follows_a_run_from_the_queue_to_its_end(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let ahead = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let created = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut stream = runtime.stream(&created.run_id, 0).await;

    assert_eq!(
        status(&next(&mut stream).await),
        Some((RunStatus::Queued, 0))
    );

    runtime
        .runs
        .clone()
        .cancel_run(CancelRunRequest {
            run_id: ahead.run_id,
            queued_only: false,
        })
        .await
        .unwrap();

    assert_eq!(
        status(&next(&mut stream).await),
        Some((RunStatus::Pending, 0))
    );

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    assert_eq!(
        status(&next(&mut stream).await),
        Some((RunStatus::Running, 1))
    );

    worker.send_events(&["one"]).await;

    let stream_run_response::Frame::Event(first) = next(&mut stream).await else {
        panic!("expected the first event while the run is running");
    };

    assert_eq!((first.attempt, first.payload.as_slice()), (1, &b"one"[..]));

    worker.send_events(&["two"]).await;
    worker.finish(RunStatus::Success).await;

    let mut rest = Vec::new();

    while let Some(frame) = timeout(WAIT, stream.message()).await.unwrap().unwrap() {
        rest.push(frame.frame.unwrap());
    }

    assert_eq!(payloads(&rest), ["two"]);
    assert_eq!(
        rest.iter().filter_map(status).collect::<Vec<_>>(),
        [(RunStatus::Success, 1)]
    );

    let Some(stream_run_response::Frame::End(end)) = rest.last() else {
        panic!("expected End last, got {rest:?}");
    };

    assert_eq!(end.run.as_ref().unwrap().status(), RunStatus::Success);
    assert!(!end.events_pruned);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_stream_replays_only_the_events_after_its_cursor(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let (run_id, stored) = finished_run(&runtime, &["one", "two", "three"]).await;

    for (after, want) in [
        (0, vec!["one", "two", "three"]),
        (stored[0].id, vec!["two", "three"]),
        (stored[2].id, vec![]),
    ] {
        let frames = runtime.stream_to_end(&run_id, after).await;

        let stream_run_response::Frame::Status(first) = &frames[0] else {
            panic!("expected Status first, got {frames:?}");
        };

        assert_eq!(first.status(), RunStatus::Success);
        assert_eq!(first.last_event_id, stored[2].id);
        assert_eq!(payloads(&frames), want, "after {after}");
        assert!(matches!(
            frames.last(),
            Some(stream_run_response::Frame::End(_))
        ));
    }

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn an_unknown_run_cannot_be_streamed(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;

    let mut stream = runtime.stream(&id(), 0).await;
    let refused = timeout(WAIT, stream.message()).await.unwrap().unwrap_err();

    assert_eq!(
        reason(&refused),
        (Code::NotFound, "RUN_NOT_FOUND".to_owned())
    );

    let refused = runtime
        .runs
        .clone()
        .stream_run(StreamRunRequest {
            run_id: id(),
            after_event_id: -1,
        })
        .await
        .unwrap_err();

    assert_eq!(refused.code(), Code::InvalidArgument);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_stream_on_another_runtime_follows_the_run_live(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let slow_polls = |config: &mut agent_runtime::config::Config| {
        config.streams.poll_interval = Duration::from_secs(20);
        config.leases.dead_after = Duration::from_secs(30);
    };
    let writing = Runtime::start_with(options.clone(), slow_polls).await;
    let reading = Runtime::start_with(options, slow_polls).await;
    let created = writing
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&writing).await;
    worker.acquired().await;

    let mut stream = reading.stream(&created.run_id, 0).await;

    assert_eq!(
        status(&next(&mut stream).await),
        Some((RunStatus::Running, 1))
    );

    worker.send_events(&["live"]).await;

    let stream_run_response::Frame::Event(event) = next(&mut stream).await else {
        panic!("expected the event");
    };

    assert_eq!(event.payload, b"live");

    reading.stop().await;
    writing.stop().await;
}
