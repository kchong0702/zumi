use std::{sync::Arc, time::Duration};

use anyhow::{Context, ensure};
use time::OffsetDateTime;
use uuid::Uuid;

use crate::{
    auth::Auth,
    clients::harness::Harness,
    config::{Config, GiteaServer},
};

use super::{domain::WikiToken, error::Error, gitea::Gitea};

#[derive(Clone)]
pub(crate) struct Wiki {
    auth: Arc<Auth>,
    pub(super) harness: Arc<Harness>,
    pub(super) gitea: Arc<Gitea>,
    token_ttl: Duration,
}

impl Wiki {
    pub(crate) fn new(
        auth: Arc<Auth>,
        harness: Arc<Harness>,
        http: reqwest::Client,
        config: GiteaServer,
    ) -> Self {
        Self {
            auth,
            harness,
            token_ttl: config.token_ttl,
            gitea: Arc::new(Gitea::new(http, config)),
        }
    }

    pub(crate) async fn issue_token(&self, run: Uuid, user: Uuid) -> Result<WikiToken, Error> {
        self.auth.check_run(run, user).await?;
        self.gitea.ensure_wiki(user).await?;

        Ok(WikiToken {
            repo_url: self.gitea.repo_url(user),
            access_token: self
                .gitea
                .create_token(user, Uuid::from_u128(rand::random()))
                .await?,
            expires_in: self.token_ttl.as_secs(),
        })
    }
}

pub async fn delete_old_wiki_tokens(config: Config) -> anyhow::Result<()> {
    let created_before = OffsetDateTime::now_utc() - config.gitea.token_ttl;

    let http = reqwest::Client::builder()
        .timeout(config.app.client_timeout)
        .build()
        .context("failed to build the HTTP client")?;

    let gitea = Gitea::new(http, config.gitea);
    let mut failures = 0;

    for user in gitea.wiki_accounts().await? {
        let tokens = match gitea.old_tokens(user, created_before).await {
            Ok(tokens) => tokens,
            Err(error) => {
                tracing::error!(%error, %user, "a user's wiki tokens could not be listed");
                failures += 1;
                continue;
            }
        };

        for token in tokens {
            if let Err(error) = gitea.delete_token(user, token).await {
                tracing::error!(%error, %user, %token, "an old wiki token could not be deleted");
                failures += 1;
            }
        }
    }

    ensure!(failures == 0, "{failures} wiki token calls to Gitea failed");

    Ok(())
}
