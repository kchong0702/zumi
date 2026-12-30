use std::sync::Arc;

use anyhow::Context;
use axum::extract::FromRef;
use keycloak_auth::Keycloak;
use sqlx::PgPool;
use tokio_util::sync::CancellationToken;

use crate::{
    auth::Auth,
    background::Background,
    clients::harness::Harness,
    config::Config,
    marketplace::{Catalog, Marketplace},
    schedules::Schedules,
    search::{Reranker, Search},
    sources::Sources,
    wiki::Wiki,
};

#[derive(Clone, FromRef)]
pub(crate) struct AppState {
    pub(crate) keycloak: Arc<Keycloak>,
    pub(crate) pool: PgPool,
    pub(crate) auth: Arc<Auth>,
    pub(crate) harness: Arc<Harness>,
    pub(crate) search: Arc<Search>,
    pub(crate) schedules: Schedules,
    pub(crate) marketplace: Marketplace,
    pub(crate) wiki: Wiki,
    pub(crate) sources: Sources,
    pub(crate) stopping: CancellationToken,
}

impl AppState {
    pub(crate) fn new(
        config: Config,
        pool: PgPool,
        background: &Background,
    ) -> anyhow::Result<Self> {
        let Config {
            app,
            auth,
            harness,
            search,
            rerank,
            sign_in,
            runs,
            schedules,
            marketplace,
            gitea,
            sources,
            ..
        } = config;

        let client = || {
            reqwest::Client::builder().user_agent(concat!("zumi-api/", env!("CARGO_PKG_VERSION")))
        };

        let http = client()
            .timeout(app.client_timeout)
            .build()
            .context("failed to build the HTTP client")?;

        let endpoint = format!(
            "{}/realms/{}/protocol/openid-connect",
            auth.url.as_str().trim_end_matches('/'),
            auth.realm
        );

        let keycloak = Arc::new(
            Keycloak::new(auth, http.clone()).context("failed to build the Keycloak client")?,
        );

        let auth = Arc::new(Auth::new(
            Arc::clone(&keycloak),
            pool.clone(),
            http.clone(),
            endpoint,
            sign_in,
            runs,
        ));

        let reranker = Reranker::new(http.clone(), rerank);

        let harness = Arc::new(Harness::new(Arc::clone(&keycloak), http.clone(), harness));

        let schedules = Schedules::new(
            Arc::clone(&auth),
            Arc::clone(&harness),
            pool.clone(),
            schedules,
            background.tasks.clone(),
        );

        let marketplace = Marketplace::new(Catalog::load(&marketplace.catalog)?, pool.clone());

        let search = Arc::new(Search::new(
            client()
                .timeout(search.timeout)
                .build()
                .context("failed to build the search client")?,
            search,
            reranker,
        ));

        let wiki = Wiki::new(Arc::clone(&auth), Arc::clone(&harness), http.clone(), gitea);

        let sources =
            Sources::new(Arc::clone(&auth), http, sources).context("sources.url is invalid")?;

        Ok(Self {
            keycloak,
            pool,
            auth,
            harness,
            search,
            schedules,
            marketplace,
            wiki,
            sources,
            stopping: background.stopping.clone(),
        })
    }
}
