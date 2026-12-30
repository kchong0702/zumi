use anyhow::Context;
use clap::{Parser, Subcommand};
use secrecy::ExposeSecret;
use sqlx::postgres::PgConnectOptions;

use crate::{agent_runs::AgentRunRepository, config::Config, db, server};

#[derive(Clone, Copy, Subcommand)]
enum Command {
    #[command(about = "Apply the database migrations")]
    Migrate,
}

#[derive(Parser)]
#[command(version, about = "Serve the channel service, or run a command")]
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

        let pool = db::connect(options, &config.database.schema_name);

        match self.command {
            None => server::serve(config, AgentRunRepository::new(pool)).await,
            Some(Command::Migrate) => db::migrate(&pool, &config.database.schema_name)
                .await
                .context("failed to migrate"),
        }
    }
}
