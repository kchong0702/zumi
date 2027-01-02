use std::{
    path::{Path, PathBuf},
    time::Duration,
};

use agent_runtime::{
    config::{Config, Database, Environment, Leases, Server, Streams, Worker},
    db,
    proto::{
        checkpoint::v1::checkpoint_service_client::CheckpointServiceClient,
        run::v1::{
            CreateRunRequest, Event, GetRunRequest, MultitaskStrategy, Run, RunStatus,
            StreamRunRequest, StreamRunResponse, run_service_client::RunServiceClient,
            stream_run_response,
        },
        thread::v1::{GetThreadRequest, Thread, thread_service_client::ThreadServiceClient},
        worker::v1::{
            AcquireRun, DispatchRequest, DispatchResponse, Finish, PublishEvents, ReleaseRun,
            RunAcquired, dispatch_request, dispatch_response, release_run,
            worker_service_client::WorkerServiceClient,
        },
    },
    server,
};
use secrecy::SecretString;
use sqlx::{ConnectOptions, PgConnection, PgPool, postgres::PgConnectOptions};
use tempfile::TempDir;
use tokio::{
    sync::{mpsc, oneshot},
    task::JoinHandle,
    time::{sleep, timeout},
};
use tokio_stream::wrappers::ReceiverStream;
use tonic::{
    Code, Status, Streaming,
    transport::{Channel, Endpoint},
};
use tonic_types::StatusExt;
use uuid::Uuid;

pub const WAIT: Duration = Duration::from_secs(5);
pub const MAX_MESSAGE_SIZE: usize = 16 << 20;
pub const ACK_DEADLINE: Duration = Duration::from_millis(500);
pub const SCHEMA: &str = "agent_runtime";
pub const GRAPH: &str = "agent";

pub fn id() -> String {
    Uuid::now_v7().to_string()
}

pub fn config(socket: PathBuf) -> Config {
    Config {
        server: Server {
            env: Environment::Dev,
            socket,
            exit_with_parent: false,
            shutdown_timeout: WAIT,
            max_message_size: MAX_MESSAGE_SIZE,
        },
        observability: telemetry::Config {
            service_name: "agent-runtime".into(),
            log_level: "warn".into(),
            log_format: telemetry::LogFormat::Text,
            tracing_enabled: false,
            trace_level: "info".into(),
            metrics_enabled: false,
            otlp_endpoint: "http://127.0.0.1:9".parse().unwrap(),
        },
        database: Database {
            url: SecretString::default(),
            schema_name: SCHEMA.into(),
            max_connections: 4,
            acquire_timeout: WAIT,
            statement_timeout: WAIT,
            keepalive_idle: Duration::from_secs(10),
        },
        leases: Leases {
            heartbeat: Duration::from_millis(200),
            dead_after: Duration::from_secs(1),
            sweep_interval: Duration::from_millis(500),
            max_attempts: 3,
            max_drains: 50,
            cancel_grace: Duration::from_secs(1),
        },
        streams: Streams {
            poll_interval: Duration::from_millis(200),
            batch_size: 64,
            batch_bytes: 1 << 20,
            batch_linger: Duration::from_millis(10),
            events_retention: Duration::from_hours(168),
        },
        worker: Worker {
            ack_deadline: ACK_DEADLINE,
        },
    }
}

pub fn reason(status: &Status) -> (Code, String) {
    let reason = status
        .get_error_details()
        .error_info()
        .map_or_default(|info| info.reason.clone());

    (status.code(), reason)
}

pub fn detail(status: &Status, key: &str) -> Option<String> {
    status
        .get_error_details()
        .error_info()
        .and_then(|info| info.metadata.get(key).cloned())
}

pub fn new_run(thread_id: &str, strategy: MultitaskStrategy) -> CreateRunRequest {
    CreateRunRequest {
        run_id: id(),
        thread_id: thread_id.to_owned(),
        graph_id: GRAPH.into(),
        input: b"{}".to_vec(),
        multitask_strategy: strategy.into(),
        yields: false,
        interrupted_by: None,
    }
}

pub fn event(payload: &str) -> Event {
    Event {
        r#type: "message".into(),
        payload: payload.as_bytes().to_vec(),
    }
}

pub fn release(outcome: release_run::Outcome) -> dispatch_request::Message {
    dispatch_request::Message::ReleaseRun(ReleaseRun {
        outcome: Some(outcome),
    })
}

pub fn finish(status: RunStatus) -> dispatch_request::Message {
    release(release_run::Outcome::Finish(Finish {
        status: status.into(),
        ..Finish::default()
    }))
}

pub async fn database(options: &PgConnectOptions) -> PgConnection {
    options
        .clone()
        .options([("search_path", SCHEMA)])
        .connect()
        .await
        .unwrap()
}

pub async fn waiting_for_locks(connection: &mut PgConnection) -> i64 {
    sqlx::query_scalar(
        "SELECT count(*) FROM pg_stat_activity \
         WHERE datname = current_database() AND wait_event_type = 'Lock'",
    )
    .fetch_one(connection)
    .await
    .unwrap()
}

pub async fn wait_for_lock_waits(connection: &mut PgConnection, count: i64) {
    for _ in 0..250 {
        if waiting_for_locks(connection).await >= count {
            return;
        }

        sleep(Duration::from_millis(20)).await;
    }

    panic!("{count} calls never waited for a lock");
}

async fn connect(socket: &Path) -> Channel {
    let endpoint = Endpoint::try_from(format!("unix://{}", socket.display())).unwrap();

    for _ in 0..250 {
        if let Ok(channel) = endpoint.connect().await {
            return channel;
        }

        sleep(Duration::from_millis(20)).await;
    }

    panic!("the runtime never listened on {}", socket.display());
}

pub struct Lessee {
    requests: mpsc::Sender<DispatchRequest>,
    responses: Streaming<DispatchResponse>,
}

impl Lessee {
    pub async fn open(runtime: &Runtime, first: dispatch_request::Message) -> Self {
        let (requests, outbound) = mpsc::channel(64);

        requests
            .send(DispatchRequest {
                message: Some(first),
            })
            .await
            .unwrap();

        let responses = runtime
            .worker
            .clone()
            .dispatch(ReceiverStream::new(outbound))
            .await
            .unwrap()
            .into_inner();

        Self {
            requests,
            responses,
        }
    }

    pub async fn acquire(runtime: &Runtime) -> Self {
        Self::open(
            runtime,
            dispatch_request::Message::AcquireRun(AcquireRun {
                graph_ids: vec![GRAPH.into()],
            }),
        )
        .await
    }

    pub async fn send(&self, message: dispatch_request::Message) {
        self.requests
            .send(DispatchRequest {
                message: Some(message),
            })
            .await
            .unwrap();
    }

    pub async fn send_events(&self, payloads: &[&str]) {
        self.send(dispatch_request::Message::PublishEvents(PublishEvents {
            events: payloads.iter().map(|payload| event(payload)).collect(),
        }))
        .await;
    }

    pub async fn next(&mut self) -> Result<Option<dispatch_response::Message>, Status> {
        timeout(WAIT, self.responses.message())
            .await
            .expect("no dispatch message arrived in time")
            .map(|response| response.and_then(|response| response.message))
    }

    pub async fn message(&mut self) -> dispatch_response::Message {
        self.next()
            .await
            .unwrap()
            .expect("the dispatch stream ended")
    }

    pub async fn quiet(&mut self, period: Duration) -> bool {
        timeout(period, self.responses.message()).await.is_err()
    }

    pub async fn acquired(&mut self) -> RunAcquired {
        match self.message().await {
            dispatch_response::Message::RunAcquired(acquired) => acquired,
            message => panic!("expected RunAcquired, got {message:?}"),
        }
    }

    pub async fn released(&mut self) -> Run {
        match self.message().await {
            dispatch_response::Message::RunReleased(released) => released.run.unwrap(),
            message => panic!("expected RunReleased, got {message:?}"),
        }
    }

    pub async fn finish(&mut self, status: RunStatus) -> Run {
        self.send(finish(status)).await;

        self.released().await
    }
}

pub struct Runtime {
    pub pool: PgPool,
    pub runs: RunServiceClient<Channel>,
    pub threads: ThreadServiceClient<Channel>,
    pub checkpoints: CheckpointServiceClient<Channel>,
    pub worker: WorkerServiceClient<Channel>,
    stop: oneshot::Sender<()>,
    server: JoinHandle<anyhow::Result<()>>,
    _socket_dir: TempDir,
}

impl Runtime {
    pub async fn start(options: PgConnectOptions) -> Self {
        Self::start_with(options, |_| {}).await
    }

    pub async fn start_with(options: PgConnectOptions, change: impl FnOnce(&mut Config)) -> Self {
        let socket_dir = tempfile::tempdir().unwrap();
        let mut config = config(socket_dir.path().join("rt.sock"));
        change(&mut config);
        let pool = db::connect(options, &config.database);

        db::migrate(&pool, SCHEMA).await.unwrap();

        let socket = config.server.socket.clone();
        let (stop, stopped) = oneshot::channel::<()>();

        let server = tokio::spawn(server::serve(config, pool.clone(), async {
            let _ = stopped.await;
        }));

        let channel = connect(&socket).await;

        Self {
            pool,
            runs: RunServiceClient::new(channel.clone()),
            threads: ThreadServiceClient::new(channel.clone()),
            checkpoints: CheckpointServiceClient::new(channel.clone())
                .max_decoding_message_size(MAX_MESSAGE_SIZE),
            worker: WorkerServiceClient::new(channel)
                .max_decoding_message_size(MAX_MESSAGE_SIZE)
                .max_encoding_message_size(MAX_MESSAGE_SIZE),
            stop,
            server,
            _socket_dir: socket_dir,
        }
    }

    pub async fn stop(self) {
        self.stop.send(()).unwrap();
        self.server.await.unwrap().unwrap();
    }

    pub async fn create(&self, request: CreateRunRequest) -> Result<Run, Status> {
        let response = self.runs.clone().create_run(request).await?.into_inner();

        Ok(response.run.unwrap())
    }

    pub async fn run(&self, run_id: &str) -> Run {
        self.runs
            .clone()
            .get_run(GetRunRequest {
                run_id: run_id.to_owned(),
                include_input: false,
            })
            .await
            .unwrap()
            .into_inner()
            .run
            .unwrap()
    }

    pub async fn wait_for_status(&self, run_id: &str, status: RunStatus) -> Run {
        for _ in 0..250 {
            let run = self.run(run_id).await;

            if run.status() == status {
                return run;
            }

            sleep(Duration::from_millis(20)).await;
        }

        panic!("run {run_id} never became {status:?}");
    }

    pub async fn stream(&self, run_id: &str, after_event_id: i64) -> Streaming<StreamRunResponse> {
        self.runs
            .clone()
            .stream_run(StreamRunRequest {
                run_id: run_id.to_owned(),
                after_event_id,
            })
            .await
            .unwrap()
            .into_inner()
    }

    pub async fn stream_to_end(
        &self,
        run_id: &str,
        after_event_id: i64,
    ) -> Vec<stream_run_response::Frame> {
        let mut stream = self.stream(run_id, after_event_id).await;
        let mut frames = Vec::new();

        while let Some(frame) = timeout(WAIT, stream.message()).await.unwrap().unwrap() {
            frames.push(frame.frame.unwrap());
        }

        frames
    }

    pub async fn thread(&self, thread_id: &str) -> Thread {
        self.threads
            .clone()
            .get_thread(GetThreadRequest {
                thread_id: thread_id.to_owned(),
            })
            .await
            .unwrap()
            .into_inner()
            .thread
            .unwrap()
    }

    pub async fn mark_running(&self, run_id: &str) {
        sqlx::query(
            "UPDATE runs SET status = 'running', attempt = attempt + 1, \
             started_at = coalesce(started_at, now()), heartbeat_at = now() \
             WHERE id = $1::uuid AND status = 'pending'",
        )
        .bind(run_id)
        .execute(&self.pool)
        .await
        .unwrap();
    }

    pub async fn pause(&self, thread_id: &str, run_id: &str) {
        sqlx::query(
            "UPDATE runs SET status = 'interrupted', attempt = greatest(attempt, 1), \
             started_at = coalesce(started_at, now()), heartbeat_at = NULL, \
             ended_at = now(), end_due_at = now() \
             WHERE id = $1::uuid",
        )
        .bind(run_id)
        .execute(&self.pool)
        .await
        .unwrap();

        sqlx::query(
            "UPDATE threads SET status = 'interrupted', interrupted_by = $2::uuid \
             WHERE id = $1::uuid",
        )
        .bind(thread_id)
        .bind(run_id)
        .execute(&self.pool)
        .await
        .unwrap();
    }
}
