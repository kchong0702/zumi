use std::{
    path::{Path, PathBuf},
    time::Duration,
};

use agent_runtime::{
    config::{Config, Database, Ends, Environment, Leases, Server, Streams},
    db,
    proto::{
        CreateRunRequest, GetRunRequest, GetThreadRequest, MultitaskStrategy, Run, Thread,
        checkpoints_client::CheckpointsClient, ends_client::EndsClient, runs_client::RunsClient,
        threads_client::ThreadsClient,
    },
    server,
};
use secrecy::SecretString;
use sqlx::{PgPool, postgres::PgConnectOptions};
use tempfile::TempDir;
use tokio::{sync::oneshot, task::JoinHandle, time::sleep};
use tonic::{
    Code, Status,
    transport::{Channel, Endpoint},
};
use tonic_types::StatusExt;
use uuid::Uuid;

pub const WAIT: Duration = Duration::from_secs(5);
pub const RETRY_AFTER: Duration = Duration::from_millis(500);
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
            max_message_size: 4 << 20,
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
            max_connections: 3,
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
        ends: Ends {
            retry_after: RETRY_AFTER,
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

pub struct Runtime {
    pub pool: PgPool,
    pub runs: RunsClient<Channel>,
    pub threads: ThreadsClient<Channel>,
    pub ends: EndsClient<Channel>,
    pub checkpoints: CheckpointsClient<Channel>,
    stop: oneshot::Sender<()>,
    server: JoinHandle<anyhow::Result<()>>,
    _socket_dir: TempDir,
}

impl Runtime {
    pub async fn start(options: PgConnectOptions) -> Self {
        let socket_dir = tempfile::tempdir().unwrap();
        let config = config(socket_dir.path().join("rt.sock"));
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
            runs: RunsClient::new(channel.clone()),
            threads: ThreadsClient::new(channel.clone()),
            ends: EndsClient::new(channel.clone()),
            checkpoints: CheckpointsClient::new(channel),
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
        let response = self.runs.clone().create(request).await?.into_inner();

        Ok(response.run.unwrap())
    }

    pub async fn run(&self, run_id: &str) -> Run {
        self.runs
            .clone()
            .get(GetRunRequest {
                run_id: run_id.to_owned(),
                include_input: false,
            })
            .await
            .unwrap()
            .into_inner()
            .run
            .unwrap()
    }

    pub async fn thread(&self, thread_id: &str) -> Thread {
        self.threads
            .clone()
            .get(GetThreadRequest {
                thread_id: thread_id.to_owned(),
            })
            .await
            .unwrap()
            .into_inner()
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
