mod error;
mod experiments;
mod gitea;
mod notes;

use std::{sync::Arc, time::Duration};

use anyhow::{Context, ensure};
use axum::{
    Json, Router,
    extract::{State, rejection::JsonRejection},
    routing::{get, post, put},
};
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;
use uuid::Uuid;

use crate::{
    auth::{Auth, Harness},
    config::{Config, GiteaServer},
    history::History,
    state::AppState,
};

use error::Error;
use gitea::Gitea;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct WikiTokenRequest {
    run_id: Uuid,
    user_id: Uuid,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct WikiToken {
    repo_url: String,
    access_token: String,
    expires_in: u64,
}

#[derive(Clone)]
pub(crate) struct Wiki {
    auth: Auth,
    history: History,
    gitea: Arc<Gitea>,
    token_ttl: Duration,
}

impl Wiki {
    pub(crate) fn new(
        auth: Auth,
        history: History,
        http: reqwest::Client,
        config: GiteaServer,
    ) -> Self {
        Self {
            auth,
            history,
            token_ttl: config.token_ttl,
            gitea: Arc::new(Gitea::new(http, config)),
        }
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

async fn wiki_token(
    State(wiki): State<Wiki>,
    _: Harness,
    request: Result<Json<WikiTokenRequest>, JsonRejection>,
) -> Result<Json<WikiToken>, Error> {
    let Json(WikiTokenRequest { run_id, user_id }) = request?;
    wiki.auth.check_run(run_id, user_id).await?;
    wiki.gitea.ensure_wiki(user_id).await?;

    Ok(Json(WikiToken {
        repo_url: wiki.gitea.repo_url(user_id),
        access_token: wiki
            .gitea
            .create_token(user_id, Uuid::from_u128(rand::random()))
            .await?,
        expires_in: wiki.token_ttl.as_secs(),
    }))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/wiki-tokens", post(wiki_token))
        .route("/api/wiki/notes", get(notes::notes))
        .route("/api/wiki/notes/{*path}", get(notes::note))
        .route("/api/wiki/files/{*path}", get(notes::file))
        .route("/api/experiments/{name}/files", get(experiments::files))
        .route(
            "/api/experiments/{name}/files/{*path}",
            put(experiments::save),
        )
}
