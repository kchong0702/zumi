use std::{future::Future, io, net::SocketAddr, sync::Arc};

use anyhow::Context;
use axum::{Router, http::StatusCode};
use sqlx::PgPool;
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    time::timeout,
};
use tower_http::timeout::TimeoutLayer;
use tracing::{info, warn};

use crate::{
    background::Background,
    config::Config,
    connections::{Provider, providers},
    mcp,
    refreshes::Refreshes,
    router::router,
    state::AppState,
};

pub fn build(
    config: Config,
    pool: PgPool,
    providers: Vec<Arc<dyn Provider>>,
    background: &Background,
) -> anyhow::Result<Router> {
    let mcp = config.mcp.clone();
    let nats = config.nats.clone();
    let run_max_age = config.runs.max_age;
    let max_source_bytes = config.sources.max_bytes;
    let max_upload_bytes = config.uploads.max_bytes;

    let state = AppState::new(config, pool, providers, background)?;

    let Background { tasks, stopping } = background;
    tasks.spawn(state.schedules.clone().keep_starting_due(stopping.clone()));

    let refreshes = Refreshes::new(
        Arc::clone(&state.auth),
        Arc::clone(&state.harness),
        state.preferences.clone(),
    );
    tasks.spawn(refreshes.keep_starting(nats, stopping.clone()));

    let mcp = mcp::router(&state, mcp, run_max_age, tasks.clone())?;

    Ok(router(state, mcp, max_source_bytes, max_upload_bytes))
}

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

pub async fn serve(config: Config, pool: PgPool) -> anyhow::Result<()> {
    let address = SocketAddr::from((config.app.host, config.app.port.get()));
    let request_timeout = config.app.request_timeout;
    let shutdown_timeout = config.app.shutdown_timeout;

    let providers = providers(&config.connections)
        .context("failed to build the client for connected accounts")?;

    let background = Background::default();
    let router = build(config, pool, providers, &background)?;

    let listener = TcpListener::bind(address)
        .await
        .with_context(|| format!("failed to listen on {address}"))?;

    let shutdown_signal = shutdown_signal().context("failed to register signal handlers")?;

    let stopping = background.stopping.clone();
    let shutdown_signal = async move {
        shutdown_signal.await;
        stopping.cancel();
    };

    let router = router.layer(TimeoutLayer::with_status_code(
        StatusCode::REQUEST_TIMEOUT,
        request_timeout,
    ));

    info!(%address, version = env!("CARGO_PKG_VERSION"), "zumi api listening");

    axum::serve(listener, router)
        .with_graceful_shutdown(shutdown_signal)
        .await?;

    if timeout(shutdown_timeout, background.shutdown())
        .await
        .is_err()
    {
        warn!("background tasks were still running at app.shutdown_timeout");
    }

    info!("zumi api stopped");

    Ok(())
}
