use std::process::ExitCode;

use anyhow::Context;
use channel_service::{config::Config, server, telemetry::Telemetry};
use tracing::error;

#[tokio::main]
async fn main() -> anyhow::Result<ExitCode> {
    if let Err(error) = dotenvy::from_path(".env")
        && !error.not_found()
    {
        return Err(error).context("failed to read .env");
    }
    let config = Config::load()?;
    let telemetry = Telemetry::init(&config.app, &config.observability)?;
    let code = match server::serve(config).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            error!("{error:#}");
            ExitCode::FAILURE
        }
    };
    telemetry.shutdown();
    Ok(code)
}
