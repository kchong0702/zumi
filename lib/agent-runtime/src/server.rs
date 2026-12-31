use std::{
    fs::{self, Permissions},
    future::Future,
    io,
    os::unix::fs::{FileTypeExt, PermissionsExt},
    path::Path,
};

use anyhow::Context;
use sqlx::PgPool;
use telemetry::OtelGrpcLayer;
use tokio::{
    io::AsyncReadExt,
    net::UnixListener,
    signal::unix::{SignalKind, signal},
    time::timeout,
};
use tokio_stream::wrappers::UnixListenerStream;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tonic::transport::Server;
use tonic_health::ServingStatus;
use tracing::{info, warn};

use crate::{
    config::Config,
    proto::{
        checkpoint::v1::checkpoint_service_server::CheckpointServiceServer,
        run::v1::run_service_server::RunServiceServer,
        thread::v1::thread_service_server::ThreadServiceServer,
        worker::v1::worker_service_server::WorkerServiceServer,
    },
    services::{CheckpointService, RunService, ThreadService, WorkerService},
    signals::Signals,
    storage,
};

const SOCKET_MODE: u32 = 0o600;

async fn parent_exit() {
    let mut stdin = tokio::io::stdin();
    let mut buffer = [0; 64];

    while let Ok(1..) = stdin.read(&mut buffer).await {}
}

pub fn shutdown_signal(exit_with_parent: bool) -> io::Result<impl Future<Output = ()>> {
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;

    Ok(async move {
        if exit_with_parent {
            parent_exit().await;
            return;
        }

        tokio::select! {
            _ = interrupt.recv() => {}
            _ = terminate.recv() => {}
        }
    })
}

fn bind(socket: &Path) -> io::Result<UnixListener> {
    match fs::symlink_metadata(socket) {
        Ok(metadata) if metadata.file_type().is_socket() => fs::remove_file(socket)?,
        Ok(_) => {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "a file that is not a socket is in the way",
            ));
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }

    let listener = UnixListener::bind(socket)?;
    fs::set_permissions(socket, Permissions::from_mode(SOCKET_MODE))?;

    Ok(listener)
}

pub async fn serve(
    config: Config,
    pool: PgPool,
    shutdown: impl Future<Output = ()>,
) -> anyhow::Result<()> {
    let socket = config.server.socket;
    let shutdown_timeout = config.server.shutdown_timeout;
    let max_message_size = config.server.max_message_size;

    storage::check_migrations(&pool).await?;

    let tasks = TaskTracker::new();
    let stopping = CancellationToken::new();

    let signals = Signals::listen(
        &pool,
        &config.database.schema_name,
        config.streams.poll_interval,
        &tasks,
        stopping.clone(),
    )
    .await
    .context("failed to listen for the database's notifications")?;

    let listener =
        bind(&socket).with_context(|| format!("failed to listen on {}", socket.display()))?;

    let (health, health_service) = tonic_health::server::health_reporter();

    let runs = RunService::new(
        pool.clone(),
        signals.clone(),
        config.streams,
        config.ended_runs.retry_after,
        tasks.clone(),
        stopping.clone(),
    );

    let worker = WorkerService::start(
        pool.clone(),
        signals,
        config.leases,
        config.streams,
        tasks.clone(),
        stopping.clone(),
    );

    let serving = Server::builder()
        .layer(OtelGrpcLayer::default())
        .add_service(health_service)
        .add_service(
            RunServiceServer::new(runs)
                .max_decoding_message_size(max_message_size)
                .max_encoding_message_size(max_message_size),
        )
        .add_service(
            ThreadServiceServer::new(ThreadService::new(pool.clone()))
                .max_decoding_message_size(max_message_size)
                .max_encoding_message_size(max_message_size),
        )
        .add_service(
            CheckpointServiceServer::new(CheckpointService::new(pool.clone()))
                .max_decoding_message_size(max_message_size)
                .max_encoding_message_size(max_message_size),
        )
        .add_service(
            WorkerServiceServer::new(worker)
                .max_decoding_message_size(max_message_size)
                .max_encoding_message_size(max_message_size),
        )
        .serve_with_incoming_shutdown(
            UnixListenerStream::new(listener),
            stopping.clone().cancelled_owned(),
        );

    tokio::pin!(serving);

    info!(socket = %socket.display(), version = env!("CARGO_PKG_VERSION"), "agent runtime listening");

    let served = tokio::select! {
        result = &mut serving => result,
        () = shutdown => {
            health.set_service_status("", ServingStatus::NotServing).await;
            stopping.cancel();

            timeout(shutdown_timeout, &mut serving).await.unwrap_or_else(|_| {
                warn!("calls were still running at server.shutdown_timeout");
                Ok(())
            })
        }
    };

    stopping.cancel();
    tasks.close();

    if timeout(shutdown_timeout, tasks.wait()).await.is_err() {
        warn!("background tasks were still running at server.shutdown_timeout");
    }

    pool.close().await;

    if let Err(error) = fs::remove_file(&socket) {
        warn!(%error, "failed to remove the socket");
    }

    info!("agent runtime stopped");

    served.context("the server failed")
}
