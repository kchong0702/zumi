use std::{
    collections::{BTreeSet, HashMap},
    sync::Arc,
};

use reqwest::Url;
use rmcp::model::Skill;
use sqlx::{PgConnection, PgPool};
use uuid::Uuid;

use crate::connections::{self, Account, Connections, Consent, Linked, Unlinked};

use super::{
    catalog::{Catalog, Content, Item, Server, SkillFiles},
    domain::{
        Approval, Connected, Install, Listed, Offered, ProviderName, Status, is_loopback,
        reconnect_needed,
    },
    error::Error,
    repository::InstallRepository,
};

async fn installs(
    connection: &mut PgConnection,
    user: Uuid,
) -> Result<HashMap<String, Install>, sqlx::Error> {
    let installs = InstallRepository::new(connection)
        .find_all_by_user(user)
        .await?;

    Ok(installs
        .into_iter()
        .map(|install| (install.item_id.clone(), install))
        .collect())
}

#[derive(Clone)]
pub(crate) struct Marketplace {
    catalog: Arc<Catalog>,
    connections: Connections,
    pool: PgPool,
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

    pub(crate) async fn list(&self, user: Uuid) -> Result<Vec<Listed>, Error> {
        let installs = installs(&mut *self.pool.acquire().await?, user).await?;
        let accounts = self.connections.accounts(user).await?;

        Ok(self
            .catalog
            .items()
            .iter()
            .map(|item| self.listed(item, installs.get(&item.id), &accounts))
            .collect())
    }

    async fn show(&self, user: Uuid, item: &Item) -> Result<Listed, Error> {
        let installs = installs(&mut *self.pool.acquire().await?, user).await?;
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
        let installs = installs(&mut *self.pool.acquire().await?, user).await?;

        let scopes: BTreeSet<&String> = self
            .siblings(item, server, &installs)
            .into_iter()
            .chain([server])
            .flat_map(|server| &server.scopes)
            .collect();

        Ok(scopes.into_iter().cloned().collect())
    }

    pub(crate) async fn consent_page(
        &self,
        user: Uuid,
        id: &str,
        consent: &Consent,
    ) -> Result<Url, Error> {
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
        let mut install = Install {
            user_id: user,
            kind: item.kind,
            item_id: item.id.clone(),
            version: item.version.clone(),
            digest: None,
            files: None,
            tools: None,
        };

        match &item.content {
            Content::BuiltIn { .. } => {}
            Content::Skill { digest, files, .. } => {
                install.digest = Some(digest.clone());
                install.files = Some(files.clone());
            }
            Content::Server(server) => {
                install.tools = Some(
                    server
                        .tools()
                        .map(|(tool, _)| tool.clone())
                        .collect::<Vec<_>>(),
                );
            }
        }

        let mut transaction = self.pool.begin().await?;

        let reinstall = InstallRepository::new(&mut transaction)
            .insert(&install)
            .await?;

        let mut replaced = None;

        if let Content::Server(server) = &item.content {
            let installs = installs(&mut transaction, user).await?;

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
            } else if !reinstall {
                return Err(connections::Error::NotGranted.into());
            }
        }

        transaction.commit().await?;

        Ok(replaced)
    }

    pub(crate) async fn install(
        &self,
        user: Uuid,
        id: &str,
        approval: Approval,
    ) -> Result<Listed, Error> {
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

    pub(crate) async fn remove(&self, user: Uuid, id: &str) -> Result<Listed, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        if matches!(item.content, Content::BuiltIn { .. }) {
            return Err(Error::BuiltIn);
        }

        let mut transaction = self.pool.begin().await?;
        InstallRepository::new(&mut transaction)
            .delete(user, &item.id)
            .await?;

        let mut unlinked = None;

        if let Content::Server(server) = &item.content {
            let installs = installs(&mut transaction, user).await?;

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
        let installs = installs(&mut *self.pool.acquire().await?, user).await?;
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
        let installs = InstallRepository::new(&mut *self.pool.acquire().await?)
            .find_all_by_user(user)
            .await?;

        Ok(installs
            .into_iter()
            .filter(|install| self.catalog.item(&install.item_id).is_some())
            .filter_map(|install| {
                let (id, digest, files) = (install.item_id, install.digest?, install.files?);

                if files.digest() == digest {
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
