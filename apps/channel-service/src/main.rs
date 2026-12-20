use std::{env, path::Path, process::ExitCode};

use channel_service::{Error, config::Config, runs::Runs, telemetry::Telemetry};
use sqlx::postgres::PgConnectOptions;
use tokio::{
    net::TcpListener,
    signal::{
        self,
        unix::{SignalKind, signal},
    },
    time::timeout,
};
use tracing::{info, warn};

async fn stopped() {
    let terminated = async {
        match signal(SignalKind::terminate()) {
            Ok(mut terminate) => {
                terminate.recv().await;
            }
            Err(_) => std::future::pending().await,
        }
    };
    tokio::select! {
        _ = signal::ctrl_c() => {}
        () = terminated => {}
    }
}

async fn serve(config: Config, runs: Runs) -> Result<(), Error> {
    let address = (config.app.host.clone(), config.app.port);
    let shutdown_timeout = config.app.shutdown_timeout;
    let version = config.app.version.clone();
    let (router, relays) = channel_service::app(config, runs)?;
    let listener = TcpListener::bind(address).await?;
    info!(address = %listener.local_addr()?, version, "channel service listening");
    axum::serve(listener, router)
        .with_graceful_shutdown(stopped())
        .await?;
    info!("channel service stopping");
    if timeout(shutdown_timeout, relays.shutdown()).await.is_err() {
        warn!("relays were still stopping at app.shutdown_timeout");
    }
    Ok(())
}

#[tokio::main]
async fn run(config: Config, command: &[String]) -> Result<(), Error> {
    let options: PgConnectOptions = config.database.url.parse()?;
    let runs = Runs::connect(options, &config.database.schema_name);
    match command {
        [] => serve(config, runs).await,
        [migrate] if migrate == "migrate" => Ok(runs.migrate().await?),
        [migrate, down] if migrate == "migrate" && down == "down" => Ok(runs.undo().await?),
        _ => Err(Error::Usage),
    }
}

fn main() -> ExitCode {
    let started = Config::load(Path::new("config.toml"))
        .map_err(Error::from)
        .and_then(|config| {
            let telemetry = Telemetry::init(&config.app, &config.observability)?;
            Ok((config, telemetry))
        });
    let (config, telemetry) = match started {
        Ok(started) => started,
        Err(error) => {
            eprintln!("channel service could not start: {error}");
            return ExitCode::FAILURE;
        }
    };
    let command: Vec<String> = env::args().skip(1).collect();
    let result = run(config, &command);
    if let Err(error) = &result {
        tracing::error!(%error, "channel service stopped");
    }
    telemetry.shutdown();
    if result.is_ok() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
