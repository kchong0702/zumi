use std::{future::Future, io, net::SocketAddr, time::Duration};

use anyhow::Context;
use axum::{
    Router,
    extract::{Request, State},
    http::StatusCode,
    middleware::{Next, from_fn_with_state},
    response::{IntoResponse, Response},
};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    time::sleep,
};
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tracing::{info, warn};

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

async fn cancel_at_timeout(
    State((timed_out, open_requests)): State<(CancellationToken, TaskTracker)>,
    request: Request,
    next: Next,
) -> Response {
    let _open = open_requests.token();

    timed_out
        .run_until_cancelled(next.run(request))
        .await
        .unwrap_or_else(|| StatusCode::SERVICE_UNAVAILABLE.into_response())
}

pub async fn serve_with_shutdown(
    listener: TcpListener,
    router: Router,
    shutdown_signal: impl Future<Output = ()>,
    shutdown_timeout: Duration,
) -> io::Result<()> {
    let token = CancellationToken::new();
    let timed_out = CancellationToken::new();
    let open_requests = TaskTracker::new();

    let router = router.layer(from_fn_with_state(
        (timed_out.clone(), open_requests.clone()),
        cancel_at_timeout,
    ));

    let server = axum::serve(listener, router)
        .with_graceful_shutdown(token.clone().cancelled_owned())
        .into_future();

    let deadline = async {
        shutdown_signal.await;
        token.cancel();
        sleep(shutdown_timeout).await;
    };

    tokio::select! {
        result = server => result,
        () = deadline => {
            warn!("requests still open at app.shutdown_timeout");
            timed_out.cancel();
            open_requests.close();
            open_requests.wait().await;
            Ok(())
        }
    }
}

pub async fn serve(config: Config) -> anyhow::Result<()> {
    let address = SocketAddr::from((config.app.host, config.app.port.get()));

    let listener = TcpListener::bind(address)
        .await
        .with_context(|| format!("failed to listen on {address}"))?;

    let shutdown_signal = shutdown_signal().context("failed to register signal handlers")?;

    info!(%address, version = env!("CARGO_PKG_VERSION"), "channel service listening");

    serve_with_shutdown(
        listener,
        router(),
        shutdown_signal,
        config.app.shutdown_timeout,
    )
    .await?;

    info!("channel service stopped");

    Ok(())
}
