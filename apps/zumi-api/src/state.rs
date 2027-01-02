use std::sync::Arc;

use anyhow::Context;
use axum::extract::FromRef;
use keycloak_auth::Keycloak;
use sqlx::PgPool;
use tokio_util::sync::CancellationToken;

use crate::{
    auth::Auth,
    background::Background,
    clients::{harness::Harness, storage::Storage},
    config::{Config, Uploads},
    connections::{Connections, Provider},
    marketplace::{Catalog, Marketplace},
    mcp::{self, ConnectedTools},
    preferences::Preferences,
    schedules::Schedules,
    search::{Reranker, Search},
    vault::Vault,
    wiki::Wiki,
};

#[derive(Clone, FromRef)]
pub(crate) struct AppState {
    pub(crate) keycloak: Arc<Keycloak>,
    pub(crate) pool: PgPool,
    pub(crate) auth: Arc<Auth>,
    pub(crate) harness: Arc<Harness>,
    pub(crate) search: Arc<Search>,
    pub(crate) preferences: Preferences,
    pub(crate) schedules: Schedules,
    pub(crate) marketplace: Marketplace,
    pub(crate) connected: ConnectedTools,
    pub(crate) wiki: Wiki,
    pub(crate) storage: Arc<Storage>,
    pub(crate) uploads: Uploads,
    pub(crate) stopping: CancellationToken,
}

impl AppState {
    pub(crate) fn new(
        config: Config,
        pool: PgPool,
        providers: Vec<Arc<dyn Provider>>,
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
            connections: connected,
            gitea,
            sources,
            uploads,
            preferences,
            hindsight,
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

        let vault = Vault::new(&sign_in.offline_token_encryption_key);

        let catalog = Catalog::load(
            &marketplace.catalog,
            &providers
                .iter()
                .map(|provider| provider.id())
                .collect::<Vec<_>>(),
            &mcp::TOOL_SCOPES.map(|(tool, _)| tool),
        )?;

        let connections = Connections::new(
            pool.clone(),
            vault.clone(),
            providers,
            background.tasks.clone(),
        );

        let auth = Arc::new(Auth::new(
            Arc::clone(&keycloak),
            pool.clone(),
            http.clone(),
            endpoint,
            vault,
            sign_in,
            runs,
        ));

        let harness = Arc::new(Harness::new(Arc::clone(&keycloak), http.clone(), harness));

        let preferences = Preferences::new(pool.clone(), preferences);

        let schedules = Schedules::new(
            Arc::clone(&auth),
            Arc::clone(&harness),
            preferences.clone(),
            pool.clone(),
            schedules,
            background.tasks.clone(),
        );

        let marketplace = Marketplace::new(catalog, connections.clone(), pool.clone());

        let search = Arc::new(Search::new(
            client()
                .timeout(search.timeout)
                .build()
                .context("failed to build the search client")?,
            search,
            Reranker::new(http.clone(), rerank),
        ));

        let connected = ConnectedTools::new(
            marketplace.clone(),
            connections,
            connected,
            hindsight,
            pool.clone(),
        );

        let wiki = Wiki::new(Arc::clone(&auth), Arc::clone(&harness), http.clone(), gitea);

        let storage = Arc::new(Storage::new(http, sources).context("sources.url is invalid")?);

        Ok(Self {
            keycloak,
            pool,
            auth,
            harness,
            search,
            preferences,
            schedules,
            marketplace,
            connected,
            wiki,
            storage,
            uploads,
            stopping: background.stopping.clone(),
        })
    }
}
