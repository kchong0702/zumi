use std::{env, path::Path, process::ExitCode};

use sqlx::postgres::PgConnectOptions;
use tokio::{
    net::TcpListener,
    signal::{
        self,
        unix::{SignalKind, signal},
    },
};
use tracing::info;
use zumi_api::{Error, config::Config, schema::Schema, telemetry::Telemetry};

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

async fn serve(config: Config, schema: Schema) -> Result<(), Error> {
    let address = (config.app.host.clone(), config.app.port);
    let version = config.app.version.clone();
    let router = zumi_api::app(config, schema.pool())?;
    let listener = TcpListener::bind(address).await?;
    info!(address = %listener.local_addr()?, version, "zumi api listening");
    axum::serve(listener, router)
        .with_graceful_shutdown(stopped())
        .await?;
    info!("zumi api stopped");
    Ok(())
}

#[tokio::main]
async fn run(config: Config, command: &[String]) -> Result<(), Error> {
    let schema = || -> Result<Schema, Error> {
        let options: PgConnectOptions = config.database.url.parse()?;
        Ok(Schema::connect(
            options,
            &config.database.schema_name,
            config.database.acquire_timeout,
        ))
    };
    match command {
        [] => {
            let schema = schema()?;
            serve(config, schema).await
        }
        [migrate] if migrate == "migrate" => Ok(schema()?.migrate().await?),
        [migrate, down] if migrate == "migrate" && down == "down" => Ok(schema()?.undo().await?),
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
            eprintln!("zumi api could not start: {error}");
            return ExitCode::FAILURE;
        }
    };
    let command: Vec<String> = env::args().skip(1).collect();
    let result = run(config, &command);
    if let Err(error) = &result {
        tracing::error!(%error, "zumi api stopped");
    }
    telemetry.shutdown();
    if result.is_ok() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
