use std::net::SocketAddr;

use anyhow::Context;
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    time::sleep,
};
use tokio_util::sync::CancellationToken;
use tracing::{info, warn};

use crate::{config::Config, router::router};

pub async fn serve(config: Config) -> anyhow::Result<()> {
    let address = SocketAddr::from((config.app.host, config.app.port.get()));
    let listener = TcpListener::bind(address)
        .await
        .with_context(|| format!("failed to listen on {address}"))?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;
    let stop = CancellationToken::new();
    let stopping = stop.clone();

    info!(%address, version = env!("CARGO_PKG_VERSION"), "channel service listening");
    let server = axum::serve(listener, router()).with_graceful_shutdown(async move {
        tokio::select! {
            _ = interrupt.recv() => {}
            _ = terminate.recv() => {}
        }
        stop.cancel();
    });
    tokio::select! {
        result = server.into_future() => result?,
        () = async {
            stopping.cancelled().await;
            sleep(config.app.shutdown_timeout).await;
        } => warn!("requests were still open at app.shutdown_timeout"),
    }
    info!("channel service stopped");
    Ok(())
}
