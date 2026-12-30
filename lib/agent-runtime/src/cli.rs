use anyhow::Context;
use clap::{Parser, Subcommand};
use secrecy::ExposeSecret;
use sqlx::postgres::PgConnectOptions;

use crate::{
    config::Config,
    server::{self, shutdown_signal},
    storage,
};

#[derive(Clone, Copy, Subcommand)]
enum Command {
    #[command(about = "Serve the runtime on its Unix socket")]
    Serve,
    #[command(about = "Apply the database migrations")]
    Migrate,
}

#[derive(Parser)]
#[command(version, about = "Serve the agent runtime, or run a command")]
pub struct Cli {
    #[command(subcommand)]
    command: Option<Command>,
}

impl Cli {
    pub async fn run(self, config: Config) -> anyhow::Result<()> {
        let options: PgConnectOptions = config
            .database
            .url
            .expose_secret()
            .parse()
            .context("database.url is invalid")?;

        let pool = storage::connect(options, &config.database);

        match self.command {
            None | Some(Command::Serve) => {
                let shutdown = shutdown_signal(config.server.exit_with_parent)
                    .context("failed to register signal handlers")?;

                server::serve(config, pool, shutdown).await
            }
            Some(Command::Migrate) => storage::migrate(&pool, &config.database.schema_name)
                .await
                .context("failed to migrate"),
        }
    }
}
