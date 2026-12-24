use std::{net::SocketAddr, time::Duration};

use anyhow::Context;
use axum::{Router, serve::Listener};
use hyper_util::{
    rt::{TokioExecutor, TokioIo},
    server::conn::auto,
    service::TowerToHyperService,
};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    task::JoinSet,
    time::timeout,
};
use tokio_util::sync::CancellationToken;
use tracing::{info, warn};

use crate::{config::Config, router::router};

pub async fn serve_until(
    mut listener: TcpListener,
    router: Router,
    stopped: impl Future<Output = ()>,
    shutdown_timeout: Duration,
) {
    let stopping = CancellationToken::new();
    let mut connections = JoinSet::new();
    tokio::pin!(stopped);
    loop {
        tokio::select! {
            () = &mut stopped => break,
            Some(_) = connections.join_next() => {}
            (stream, _) = Listener::accept(&mut listener) => {
                let service = TowerToHyperService::new(router.clone());
                let stopping = stopping.clone();
                connections.spawn(async move {
                    let server = auto::Builder::new(TokioExecutor::new());
                    let connection =
                        server.serve_connection_with_upgrades(TokioIo::new(stream), service);
                    tokio::pin!(connection);
                    tokio::select! {
                        _ = connection.as_mut() => return,
                        () = stopping.cancelled() => connection.as_mut().graceful_shutdown(),
                    }
                    let _ = connection.await;
                });
            }
        }
    }
    drop(listener);
    stopping.cancel();
    let finished = async { while connections.join_next().await.is_some() {} };
    if timeout(shutdown_timeout, finished).await.is_err() {
        warn!("cancelled the requests still open at app.shutdown_timeout");
        connections.shutdown().await;
    }
}

pub async fn serve(config: Config) -> anyhow::Result<()> {
    let address = SocketAddr::from((config.app.host, config.app.port.get()));
    let listener = TcpListener::bind(address)
        .await
        .with_context(|| format!("failed to listen on {address}"))?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;

    info!(%address, version = env!("CARGO_PKG_VERSION"), "channel service listening");
    let stopped = async {
        tokio::select! {
            _ = interrupt.recv() => {}
            _ = terminate.recv() => {}
        }
    };
    serve_until(listener, router(), stopped, config.app.shutdown_timeout).await;
    info!("channel service stopped");
    Ok(())
}
