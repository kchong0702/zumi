use std::{future::Future, io, net::SocketAddr, sync::Arc};

use anyhow::Context;
use axum::{Router, http::StatusCode};
use keycloak_auth::Keycloak;
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    sync::Semaphore,
};
use tokio_util::sync::CancellationToken;
use tower_http::timeout::TimeoutLayer;
use tracing::info;

use crate::{
    agent_runs::AgentRunRepository,
    clients::{harness::Harness, zumi_api::ZumiApi},
    config::Config,
    relay::Relays,
    router::router,
    socket::Sockets,
    started_runs::StartedRuns,
    users::Users,
};

pub fn build(config: Config, runs: AgentRunRepository) -> anyhow::Result<(Router, Arc<Relays>)> {
    let Config {
        app,
        auth,
        harness,
        zumi_api,
        nats,
        relay,
        websocket,
        ..
    } = config;

    let http = reqwest::Client::builder()
        .connect_timeout(app.header_timeout)
        .read_timeout(harness.idle_timeout)
        .build()
        .context("failed to build the HTTP client")?;

    let keycloak =
        Arc::new(Keycloak::new(auth, http.clone()).context("failed to build the Keycloak client")?);

    let zumi_api = ZumiApi::new(http.clone(), Arc::clone(&keycloak), &zumi_api);

    let shutdown = CancellationToken::new();
    let users = Arc::new(Users::new(websocket.send_buffer, shutdown.clone()));

    let relays = Arc::new(Relays::new(
        http,
        zumi_api,
        Arc::clone(&keycloak),
        runs.clone(),
        Arc::clone(&users),
        relay,
        shutdown.clone(),
    ));

    let started_runs = Arc::new(StartedRuns::new(
        runs.clone(),
        Arc::clone(&users),
        Arc::clone(&relays),
    ));

    let reading = Arc::clone(&started_runs).keep_reading(nats, shutdown.clone());
    tokio::spawn(relays.track(reading));

    let sockets = Sockets {
        unauthenticated: Arc::new(Semaphore::new(websocket.max_unauthenticated.get())),
        config: websocket,
        cancel_timeout: harness.cancel_timeout,
        keycloak,
        users,
        relays: Arc::clone(&relays),
        runs,
        started_runs,
        shutdown,
    };

    Ok((router(Arc::new(sockets)), relays))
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

pub async fn serve(config: Config, runs: AgentRunRepository) -> anyhow::Result<()> {
    let address = SocketAddr::from((config.app.host, config.app.port.get()));
    let request_timeout = config.app.request_timeout;
    let shutdown_timeout = config.app.shutdown_timeout;

    let (router, relays) = build(config, runs)?;

    let listener = TcpListener::bind(address)
        .await
        .with_context(|| format!("failed to listen on {address}"))?;

    let shutdown_signal = shutdown_signal().context("failed to register signal handlers")?;

    let router = router.layer(TimeoutLayer::with_status_code(
        StatusCode::REQUEST_TIMEOUT,
        request_timeout,
    ));

    info!(%address, version = env!("CARGO_PKG_VERSION"), "channel service listening");

    axum::serve(listener, router)
        .with_graceful_shutdown(shutdown_signal)
        .await?;
    relays.shutdown(shutdown_timeout).await;

    info!("channel service stopped");

    Ok(())
}
