use std::{future::Future, io, net::SocketAddr};

use anyhow::Context;
use axum::http::StatusCode;
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
};
use tower_http::timeout::TimeoutLayer;
use tracing::info;

use crate::{config::Config, router::router};

fn shutdown_signal() -> io::Result<impl Future<Output = ()>> {
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;

    Ok(async move {
        tokio::select! {
            _ = interrupt.recv() => {}
            _ = terminate.recv() => {}
        }
    })
}

pub async fn serve(config: Config) -> anyhow::Result<()> {
    let address = SocketAddr::from((config.app.host, config.app.port.get()));

    let listener = TcpListener::bind(address)
        .await
        .with_context(|| format!("failed to listen on {address}"))?;

    let shutdown_signal = shutdown_signal().context("failed to register signal handlers")?;

    let router = router().layer(TimeoutLayer::with_status_code(
        StatusCode::REQUEST_TIMEOUT,
        config.app.request_timeout,
    ));

    info!(%address, version = env!("CARGO_PKG_VERSION"), "channel service listening");

    axum::serve(listener, router)
        .with_graceful_shutdown(shutdown_signal)
        .await?;

    info!("channel service stopped");

    Ok(())
}
