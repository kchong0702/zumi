use std::process::ExitCode;

use agent_runtime::{cli::Cli, config::Config};
use anyhow::Context;
use clap::Parser;
use telemetry::{Service, Telemetry};
use tracing::error;

#[tokio::main]
async fn main() -> anyhow::Result<ExitCode> {
    let cli = Cli::parse();

    if let Err(error) = dotenvy::from_path(".env")
        && !error.not_found()
    {
        return Err(error).context("failed to read .env");
    }

    let config = Config::load()?;

    let telemetry = Telemetry::init(
        &config.observability,
        &Service {
            version: env!("CARGO_PKG_VERSION"),
            environment: config.server.env.as_str(),
            disabled_log_targets: &[],
        },
    )?;

    let code = match cli.run(config).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            error!("{error:#}");
            ExitCode::FAILURE
        }
    };

    telemetry.shutdown();

    Ok(code)
}
