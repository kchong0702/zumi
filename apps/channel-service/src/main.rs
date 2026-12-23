use std::process::ExitCode;

use anyhow::Context;
use channel_service::{config::Config, server, telemetry::Telemetry};
use clap::Parser;
use tracing::error;

#[derive(Parser)]
#[command(version, about = "Serve the channel service")]
struct Cli {}

#[tokio::main]
async fn run(config: Config) -> anyhow::Result<()> {
    server::serve(config).await
}

fn main() -> anyhow::Result<ExitCode> {
    Cli::parse();
    if let Err(error) = dotenvy::from_path(".env")
        && !error.not_found()
    {
        return Err(error).context("failed to read .env");
    }
    let config = Config::load()?;
    let telemetry = Telemetry::init(&config.app, &config.observability)?;
    let code = match run(config) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            error!("{error:#}");
            ExitCode::FAILURE
        }
    };
    telemetry.shutdown();
    Ok(code)
}
