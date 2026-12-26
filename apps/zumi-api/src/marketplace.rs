mod catalog;
mod error;
mod skill;

use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    sync::Arc,
};

use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::{get, post, put},
};
use keycloak_auth::User;
use reqwest::Url;
use rmcp::model::Skill;
use serde::{Deserialize, Serialize};
use sqlx::{PgExecutor, PgPool, types};
use uuid::Uuid;

pub(crate) use catalog::{Catalog, Write};
pub(crate) use error::Error;
pub use error::{CatalogError, Problem, SkillError};

use catalog::{Content, Item, Kind, Permission, Server};
use skill::SkillFiles;

use crate::{
    connections::{self, Account, Authorization, Connections, Consent, Linked, Unlinked},
    state::AppState,
};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    BuiltIn,
    Available,
    Active,
    UpdateAvailable,
    ReconnectNeeded,
    NotSetUp,
}

#[derive(Serialize)]
struct ProviderName {
    id: &'static str,
    name: &'static str,
}

#[derive(Serialize)]
struct Listed {
    id: String,
    kind: Kind,
    name: String,
    description: String,
    category: String,
    version: String,
    publisher: String,
    instruction: Option<String>,
    transport: Option<&'static str>,
    url: Option<Url>,
    tools: Vec<String>,
    permissions: Vec<Permission>,
    status: Status,
    provider: Option<ProviderName>,
    account: Option<String>,
}

#[derive(Deserialize)]
struct Approval {
    version: String,
    authorization: Option<Authorization>,
}

struct Install {
    item_id: String,
    version: String,
    tools: Option<Vec<String>>,
}

pub(crate) struct Offered {
    pub(crate) name: String,
    pub(crate) write: Option<Write>,
}

pub(crate) struct Connected {
    pub(crate) id: String,
    pub(crate) url: Url,
    pub(crate) provider: String,
    pub(crate) tools: BTreeMap<String, Offered>,
    pub(crate) reconnect_needed: bool,
}

#[derive(Serialize)]
struct ConsentPage {
    url: Url,
}

fn reconnect_needed(
    item: &Item,
    server: &Server,
    version: &str,
    account: Option<&Account>,
) -> bool {
    account.is_none_or(|account| {
        account.reconnect_needed
            || (version == item.version
                && !server
                    .scopes
                    .iter()
                    .all(|scope| account.scopes.contains(scope)))
    })
}

fn is_loopback(redirect_uri: &str) -> bool {
    redirect_uri
        .strip_prefix("http://127.0.0.1:")
        .is_some_and(|port| {
            port.parse::<u16>()
                .is_ok_and(|parsed| parsed > 0 && parsed.to_string() == port)
        })
}

#[derive(Clone)]
pub(crate) struct Marketplace {
    catalog: Arc<Catalog>,
    connections: Connections,
    pool: PgPool,
}

async fn installs(
    executor: impl PgExecutor<'_>,
    user: Uuid,
) -> Result<HashMap<String, Install>, sqlx::Error> {
    let installs = sqlx::query_as!(
        Install,
        "SELECT item_id, version, tools FROM marketplace_installs WHERE user_id = $1",
        user
    )
    .fetch_all(executor)
    .await?;

    Ok(installs
        .into_iter()
        .map(|install| (install.item_id.clone(), install))
        .collect())
}

impl Marketplace {
    pub(crate) fn new(catalog: Catalog, connections: Connections, pool: PgPool) -> Self {
        Self {
            catalog: Arc::new(catalog),
            connections,
            pool,
        }
    }

    fn listed(
        &self,
        item: &Item,
        installed: Option<&Install>,
        accounts: &HashMap<String, Account>,
    ) -> Listed {
        let current = |install: &Install| {
            if install.version == item.version {
                Status::Active
            } else {
                Status::UpdateAvailable
            }
        };

        let mut listed = Listed {
            id: item.id.clone(),
            kind: item.kind,
            name: item.name.clone(),
            description: item.description.clone(),
            category: item.category.clone(),
            version: item.version.clone(),
            publisher: item.publisher.clone(),
            instruction: None,
            transport: None,
            url: None,
            tools: Vec::new(),
            permissions: item.permissions.clone(),
            status: installed.map_or(Status::Available, current),
            provider: None,
            account: None,
        };

        match &item.content {
            Content::BuiltIn { instruction } => {
                listed.instruction = Some(instruction.clone());
                listed.status = Status::BuiltIn;
            }
            Content::Skill { instruction, .. } => listed.instruction = Some(instruction.clone()),
            Content::Server(server) => {
                let account = accounts.get(&server.provider);
                listed.transport = Some("HTTP");
                listed.url = Some(server.url.clone());
                listed.tools = server.tools().map(|(tool, _)| tool.clone()).collect();

                listed.provider =
                    self.connections
                        .provider(&server.provider)
                        .map(|provider| ProviderName {
                            id: provider.id(),
                            name: provider.name(),
                        });

                if self.connections.ready(&server.provider).is_err() {
                    listed.status = Status::NotSetUp;
                } else if let Some(install) = installed {
                    listed.account = account.map(|account| account.name.clone());

                    if reconnect_needed(item, server, &install.version, account) {
                        listed.status = Status::ReconnectNeeded;
                    }
                }
            }
        }

        listed
    }

    async fn list(&self, user: Uuid) -> Result<Vec<Listed>, Error> {
        let installs = installs(&self.pool, user).await?;
        let accounts = self.connections.accounts(user).await?;

        Ok(self
            .catalog
            .items()
            .iter()
            .map(|item| self.listed(item, installs.get(&item.id), &accounts))
            .collect())
    }

    async fn show(&self, user: Uuid, item: &Item) -> Result<Listed, Error> {
        let installs = installs(&self.pool, user).await?;
        let accounts = self.connections.accounts(user).await?;

        Ok(self.listed(item, installs.get(&item.id), &accounts))
    }

    fn siblings(
        &self,
        item: &Item,
        server: &Server,
        installs: &HashMap<String, Install>,
    ) -> Vec<&Server> {
        self.catalog
            .items()
            .iter()
            .filter(|other| other.id != item.id && installs.contains_key(&other.id))
            .filter_map(|other| match &other.content {
                Content::Server(other) if other.provider == server.provider => Some(other),
                _ => None,
            })
            .collect()
    }

    async fn scopes(&self, user: Uuid, item: &Item, server: &Server) -> Result<Vec<String>, Error> {
        let installs = installs(&self.pool, user).await?;

        let scopes: BTreeSet<&String> = self
            .siblings(item, server, &installs)
            .into_iter()
            .chain([server])
            .flat_map(|server| &server.scopes)
            .collect();

        Ok(scopes.into_iter().cloned().collect())
    }

    async fn consent_page(&self, user: Uuid, id: &str, consent: &Consent) -> Result<Url, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        let server = match &item.content {
            Content::BuiltIn { .. } => return Err(Error::BuiltIn),
            Content::Skill { .. } => return Err(Error::Invalid),
            Content::Server(server) => server,
        };

        let provider = self.connections.ready(&server.provider)?;

        if !is_loopback(&consent.redirect_uri)
            || consent.code_challenge.is_empty()
            || consent.state.is_empty()
        {
            return Err(Error::Invalid);
        }

        Ok(provider.consent_url(&self.scopes(user, item, server).await?, consent))
    }

    async fn store(
        &self,
        user: Uuid,
        item: &Item,
        linked: Option<&Linked>,
    ) -> Result<Option<Unlinked>, Error> {
        let mut transaction = self.pool.begin().await?;

        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text, 0))",
            user
        )
        .execute(&mut *transaction)
        .await?;

        let (mut digest, mut files, mut tools, mut replaced) = (None, None, None, None);

        match &item.content {
            Content::BuiltIn { .. } => {}
            Content::Skill {
                digest: pinned,
                files: served,
                ..
            } => {
                digest = Some(pinned);
                files = Some(types::Json(served));
            }
            Content::Server(server) => {
                tools = Some(
                    server
                        .tools()
                        .map(|(tool, _)| tool.clone())
                        .collect::<Vec<_>>(),
                );

                let installs = installs(&mut *transaction, user).await?;

                if let Some(linked) = linked {
                    replaced = self
                        .connections
                        .unlink(&mut transaction, user, &server.provider)
                        .await?;

                    if replaced
                        .as_ref()
                        .is_some_and(|old| old.account != linked.account)
                        && !self.siblings(item, server, &installs).is_empty()
                    {
                        return Err(Error::OtherAccount);
                    }

                    self.connections
                        .link(&mut transaction, user, &server.provider, linked)
                        .await?;
                } else if !installs.contains_key(&item.id) {
                    return Err(connections::Error::NotGranted.into());
                }
            }
        }

        sqlx::query!(
            "INSERT INTO marketplace_installs \
             (user_id, kind, item_id, version, digest, files, tools) \
             VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (user_id, item_id) DO UPDATE \
             SET version = $4, digest = $5, files = $6, tools = $7, approved_at = now()",
            user,
            item.kind as _,
            &item.id,
            &item.version,
            digest,
            files as _,
            tools.as_deref()
        )
        .execute(&mut *transaction)
        .await?;

        transaction.commit().await?;

        Ok(replaced)
    }

    async fn install(&self, user: Uuid, id: &str, approval: Approval) -> Result<Listed, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        if matches!(item.content, Content::BuiltIn { .. }) {
            return Err(Error::BuiltIn);
        }

        if approval.version != item.version {
            return Err(Error::Changed);
        }

        let linked = match (&item.content, &approval.authorization) {
            (Content::Server(server), Some(authorization)) => {
                if !is_loopback(&authorization.redirect_uri) {
                    return Err(Error::Invalid);
                }

                let scopes = self.scopes(user, item, server).await?;

                Some(
                    self.connections
                        .redeem(&server.provider, authorization, &scopes)
                        .await?,
                )
            }
            (Content::Server(server), None) => {
                self.connections.ready(&server.provider)?;
                None
            }
            _ => None,
        };

        let stored = self.store(user, item, linked.as_ref()).await;

        if let Content::Server(server) = &item.content {
            let ended = match (&stored, &linked) {
                (Ok(replaced), _) => replaced.clone(),
                (Err(error), Some(linked)) => {
                    tracing::warn!(%error, id, "a new connection was not stored");
                    Some(Unlinked::from(linked))
                }
                (Err(_), None) => None,
            };

            if let Some(ended) = ended {
                self.connections.revoke(&server.provider, ended).await;
            }
        }

        stored?;

        self.show(user, item).await
    }

    async fn remove(&self, user: Uuid, id: &str) -> Result<Listed, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        if matches!(item.content, Content::BuiltIn { .. }) {
            return Err(Error::BuiltIn);
        }

        let mut transaction = self.pool.begin().await?;

        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text, 0))",
            user
        )
        .execute(&mut *transaction)
        .await?;

        sqlx::query!(
            "DELETE FROM marketplace_installs WHERE user_id = $1 AND item_id = $2",
            user,
            &item.id
        )
        .execute(&mut *transaction)
        .await?;

        let mut unlinked = None;

        if let Content::Server(server) = &item.content {
            let installs = installs(&mut *transaction, user).await?;

            if self.siblings(item, server, &installs).is_empty() {
                unlinked = self
                    .connections
                    .unlink(&mut transaction, user, &server.provider)
                    .await?
                    .map(|account| (&server.provider, account));
            }
        }

        transaction.commit().await?;

        if let Some((provider, account)) = unlinked {
            self.connections.revoke(provider, account).await;
        }

        self.show(user, item).await
    }

    pub(crate) fn offers(&self, tool: &str) -> Option<&str> {
        self.catalog.items().iter().find_map(|item| {
            let Content::Server(server) = &item.content else {
                return None;
            };

            server
                .tools()
                .any(|(name, _)| item.exposed(name) == tool)
                .then_some(item.name.as_str())
        })
    }

    pub(crate) async fn connected(&self, user: Uuid) -> Result<Vec<Connected>, Error> {
        let installs = installs(&self.pool, user).await?;
        let accounts = self.connections.accounts(user).await?;

        Ok(self
            .catalog
            .items()
            .iter()
            .filter_map(|item| {
                let Content::Server(server) = &item.content else {
                    return None;
                };

                let install = installs.get(&item.id)?;

                Some(Connected {
                    id: item.id.clone(),
                    url: server.url.clone(),
                    provider: server.provider.clone(),
                    tools: server
                        .tools()
                        .filter(|(tool, _)| {
                            install
                                .tools
                                .as_ref()
                                .is_some_and(|approved| approved.contains(tool))
                        })
                        .map(|(tool, write)| {
                            (
                                item.exposed(tool),
                                Offered {
                                    name: write
                                        .and_then(|write| write.tool.as_ref())
                                        .unwrap_or(tool)
                                        .clone(),
                                    write: write.cloned(),
                                },
                            )
                        })
                        .collect(),
                    reconnect_needed: reconnect_needed(
                        item,
                        server,
                        &install.version,
                        accounts.get(&server.provider),
                    ),
                })
            })
            .collect())
    }

    async fn approved_skills(&self, user: Uuid) -> Result<Vec<(String, SkillFiles)>, Error> {
        let installs = sqlx::query!(
            r#"
                SELECT item_id, digest AS "digest!", files AS "files!: types::Json<SkillFiles>"
                FROM marketplace_installs
                WHERE user_id = $1 AND files IS NOT NULL ORDER BY item_id
            "#,
            user
        )
        .fetch_all(&self.pool)
        .await?;

        Ok(installs
            .into_iter()
            .filter(|install| self.catalog.item(&install.item_id).is_some())
            .filter_map(|install| {
                let (id, types::Json(files)) = (install.item_id, install.files);

                if files.digest() == install.digest {
                    Some((id, files))
                } else {
                    tracing::error!(%user, id, "an installed skill's files don't match its digest");
                    None
                }
            })
            .collect())
    }

    pub(crate) async fn skills(&self, user: Uuid) -> Result<Vec<Skill>, Error> {
        Ok(self
            .approved_skills(user)
            .await?
            .into_iter()
            .filter_map(|(id, files)| {
                files
                    .manifest(&id)
                    .inspect_err(|error| {
                        tracing::error!(%error, id, "an installed skill can't be served");
                    })
                    .ok()
            })
            .collect())
    }

    pub(crate) async fn skill_text(&self, user: Uuid, uri: &str) -> Result<Option<String>, Error> {
        Ok(self
            .approved_skills(user)
            .await?
            .iter()
            .find_map(|(id, files)| files.text(id, uri).map(str::to_owned)))
    }
}

async fn items(
    State(marketplace): State<Marketplace>,
    user: User,
) -> Result<Json<Vec<Listed>>, Error> {
    Ok(Json(marketplace.list(user.id).await?))
}

async fn install(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
    approval: Result<Json<Approval>, JsonRejection>,
) -> Result<Json<Listed>, Error> {
    let Path(id) = id?;
    let Json(approval) = approval?;

    Ok(Json(marketplace.install(user.id, &id, approval).await?))
}

async fn remove(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
) -> Result<Json<Listed>, Error> {
    let Path(id) = id?;

    Ok(Json(marketplace.remove(user.id, &id).await?))
}

async fn consent_page(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
    consent: Result<Json<Consent>, JsonRejection>,
) -> Result<Json<ConsentPage>, Error> {
    let Path(id) = id?;
    let Json(consent) = consent?;

    Ok(Json(ConsentPage {
        url: marketplace.consent_page(user.id, &id, &consent).await?,
    }))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/marketplace", get(items))
        .route("/api/marketplace/{id}", put(install).delete(remove))
        .route("/api/marketplace/{id}/authorization", post(consent_page))
}
