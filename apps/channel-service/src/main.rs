use std::process::ExitCode;

use anyhow::Context;
use channel_service::{config::Config, runs::Runs, server};
use clap::{Parser, Subcommand, ValueEnum};
use secrecy::ExposeSecret;
use sqlx::postgres::PgConnectOptions;
use telemetry::{Service, Telemetry};
use tracing::error;

#[derive(Clone, Copy, ValueEnum)]
enum Direction {
    Up,
    Down,
}

#[derive(Clone, Copy, Subcommand)]
enum Command {
    #[command(about = "Apply the database migrations, or revert them all with `down`")]
    Migrate {
        #[arg(default_value = "up")]
        direction: Direction,
    },
}

#[derive(Parser)]
#[command(version, about = "Serve the channel service, or run a command")]
struct Cli {
    #[command(subcommand)]
    command: Option<Command>,
}

async fn run(config: Config, command: Option<Command>) -> anyhow::Result<()> {
    let options: PgConnectOptions = config
        .database
        .url
        .expose_secret()
        .parse()
        .context("database.url is invalid")?;

    let runs = Runs::connect(options, &config.database.schema_name);

    match command {
        None => server::serve(config, runs).await,
        Some(Command::Migrate {
            direction: Direction::Up,
        }) => runs.migrate().await.context("failed to migrate"),
        Some(Command::Migrate {
            direction: Direction::Down,
        }) => runs.undo().await.context("failed to migrate down"),
    }
}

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
            environment: config.app.env.as_str(),
            disabled_log_targets: &[],
        },
    )?;

    let code = match run(config, cli.command).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            error!("{error:#}");
            ExitCode::FAILURE
        }
    };

    telemetry.shutdown();

    Ok(code)
}
