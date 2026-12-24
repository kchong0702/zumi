use anyhow::Context;
use clap::Parser;
use zumi_api::{config::Config, server, telemetry::Telemetry};

#[derive(Parser)]
#[command(version, about = "Serve the Zumi API")]
struct Cli {}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    Cli::parse();
    if let Err(error) = dotenvy::from_path(".env")
        && !error.not_found()
    {
        return Err(error).context("failed to read .env");
    }
    let config = Config::load()?;
    let telemetry = Telemetry::init(&config.app, &config.observability)?;
    let result = server::serve(config).await;
    telemetry.shutdown();
    result
}
