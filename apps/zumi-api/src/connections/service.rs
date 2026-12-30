use std::{
    collections::{BTreeMap, HashMap},
    sync::{Arc, Mutex, PoisonError},
};

use sqlx::{PgConnection, PgPool};
use time::OffsetDateTime;
use tokio_util::task::TaskTracker;
use uuid::Uuid;

use crate::{config, vault::Vault};

use super::{
    domain::{Account, Authorization, Linked, Provider, Tokens, Unlinked, owner},
    error::{Error, ProviderError},
    google::Google,
    repository::ConnectedAccountRepository,
};

/// The providers users can connect.
///
/// # Errors
///
/// Fails when the HTTP client can't be built.
pub fn providers(config: &config::Connections) -> Result<Vec<Arc<dyn Provider>>, reqwest::Error> {
    let http = reqwest::Client::builder().timeout(config.timeout).build()?;

    Ok(vec![Arc::new(Google::new(http, config.google.clone()))])
}

type Refreshing = HashMap<(Uuid, String), Arc<tokio::sync::Mutex<()>>>;

#[derive(Clone)]
pub(crate) struct Connections {
    pool: PgPool,
    vault: Vault,
    providers: Arc<BTreeMap<&'static str, Arc<dyn Provider>>>,
    refreshing: Arc<Mutex<Refreshing>>,
    tasks: TaskTracker,
}

impl Connections {
    pub(crate) fn new(
        pool: PgPool,
        vault: Vault,
        providers: Vec<Arc<dyn Provider>>,
        tasks: TaskTracker,
    ) -> Self {
        Self {
            pool,
            vault,
            providers: Arc::new(
                providers
                    .into_iter()
                    .map(|provider| (provider.id(), provider))
                    .collect(),
            ),
            refreshing: Arc::default(),
            tasks,
        }
    }

    pub(crate) fn provider(&self, id: &str) -> Option<&dyn Provider> {
        self.providers.get(id).map(AsRef::as_ref)
    }

    pub(crate) fn ready(&self, id: &str) -> Result<&dyn Provider, Error> {
        self.provider(id)
            .filter(|provider| provider.is_set_up())
            .ok_or(Error::NotSetUp)
    }

    fn tokens(&self, account: &Account) -> Option<Tokens> {
        let (user, provider) = (account.user_id, account.provider.as_str());

        let tokens = self
            .vault
            .open(&owner(user, provider), &account.tokens, &account.nonce)
            .and_then(|tokens| serde_json::from_str(&tokens).ok());

        if tokens.is_none() {
            tracing::error!(%user, provider, "a connected account's tokens could not be decrypted");
        }

        tokens
    }

    pub(crate) async fn accounts(&self, user: Uuid) -> Result<HashMap<String, Account>, Error> {
        let mut connection = self.pool.acquire().await?;

        let accounts = ConnectedAccountRepository::new(&mut connection)
            .find_all_by_user(user)
            .await?;

        Ok(accounts
            .into_iter()
            .map(|account| (account.provider.clone(), account))
            .collect())
    }

    pub(crate) async fn revoke(&self, provider: &str, unlinked: Unlinked) {
        let (Some(adapter), Some(token)) = (self.provider(provider), unlinked.token) else {
            return;
        };

        let used: Result<_, sqlx::Error> = if adapter.revokes_the_account() {
            async {
                let mut connection = self.pool.acquire().await?;

                ConnectedAccountRepository::new(&mut connection)
                    .find_by_account(provider, &unlinked.account)
                    .await
            }
            .await
        } else {
            Ok(None)
        };

        match used {
            Ok(Some(_)) => {}
            Ok(None) => {
                if let Err(error) = adapter.revoke(&token).await {
                    tracing::warn!(%error, provider, "a connected account could not be revoked");
                }
            }
            Err(error) => {
                tracing::warn!(%error, provider, "a connected account was not revoked");
            }
        }
    }

    pub(crate) async fn redeem(
        &self,
        provider: &str,
        authorization: &Authorization,
        scopes: &[String],
    ) -> Result<Linked, Error> {
        let linked =
            self.ready(provider)?
                .redeem(authorization)
                .await
                .map_err(|error| match error {
                    ProviderError::Refused => Error::NotGranted,
                    error => Error::Provider(error),
                })?;

        if scopes.iter().all(|scope| linked.scopes.contains(scope)) {
            return Ok(linked);
        }

        self.revoke(provider, Unlinked::from(&linked)).await;

        Err(Error::NotGranted)
    }

    pub(crate) async fn link(
        &self,
        transaction: &mut PgConnection,
        user: Uuid,
        provider: &str,
        linked: &Linked,
    ) -> Result<(), Error> {
        let (tokens, nonce) = self.vault.seal(
            &owner(user, provider),
            &serde_json::to_string(&Tokens {
                access_token: linked.grant.access_token.clone(),
                refresh_token: linked.grant.refresh_token.clone(),
            })?,
        )?;

        let now = OffsetDateTime::now_utc();

        let account = Account {
            user_id: user,
            provider: provider.to_owned(),
            name: linked.account.clone(),
            scopes: linked.scopes.clone(),
            tokens,
            nonce: nonce.to_vec(),
            expires_at: linked.grant.expires_in.map(|expires_in| now + expires_in),
            reconnect_needed: false,
        };

        ConnectedAccountRepository::new(transaction)
            .insert(&account)
            .await?;

        Ok(())
    }

    pub(crate) async fn unlink(
        &self,
        transaction: &mut PgConnection,
        user: Uuid,
        provider: &str,
    ) -> Result<Option<Unlinked>, Error> {
        let deleted = ConnectedAccountRepository::new(transaction)
            .delete(user, provider)
            .await?;

        Ok(deleted.map(|deleted| Unlinked {
            token: self
                .tokens(&deleted)
                .map(|tokens| tokens.refresh_token.unwrap_or(tokens.access_token)),
            account: deleted.name,
        }))
    }

    async fn current(&self, user: Uuid, provider: &str) -> Result<Account, Error> {
        ConnectedAccountRepository::new(&mut *self.pool.acquire().await?)
            .find(user, provider)
            .await?
            .filter(|account| !account.reconnect_needed)
            .ok_or(Error::ReconnectNeeded)
    }

    async fn replaced(&self, user: Uuid, provider: &str) -> Result<String, Error> {
        let account = self.current(user, provider).await?;

        self.tokens(&account)
            .map(|tokens| tokens.access_token)
            .ok_or(Error::ReconnectNeeded)
    }

    async fn refresh(
        &self,
        user: Uuid,
        provider: &str,
        refused: Option<&str>,
    ) -> Result<String, Error> {
        let lock = Arc::clone(
            self.refreshing
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .entry((user, provider.to_owned()))
                .or_default(),
        );

        let _held = lock.lock().await;
        let mut account = self.current(user, provider).await?;
        let tokens = self.tokens(&account);

        if let Some(tokens) = &tokens
            && tokens.usable(account.fresh(OffsetDateTime::now_utc()), refused)
        {
            return Ok(tokens.access_token.clone());
        }

        let refreshed = match tokens.and_then(|tokens| tokens.refresh_token) {
            Some(refresh_token) => match self.ready(provider)?.refresh(&refresh_token).await {
                Ok(grant) => Some((grant, refresh_token)),
                Err(ProviderError::Refused) => None,
                Err(error) => return Err(Error::Provider(error)),
            },
            None => None,
        };

        let expected = account.nonce.clone();

        let Some((grant, refresh_token)) = refreshed else {
            account.reconnect();

            let marked = ConnectedAccountRepository::new(&mut *self.pool.acquire().await?)
                .update(&account, &expected)
                .await?;

            if !marked {
                return self.replaced(user, provider).await;
            }

            return Err(Error::ReconnectNeeded);
        };

        let tokens = Tokens {
            access_token: grant.access_token,
            refresh_token: Some(grant.refresh_token.unwrap_or(refresh_token)),
        };

        let (sealed, nonce) = self
            .vault
            .seal(&owner(user, provider), &serde_json::to_string(&tokens)?)?;

        let now = OffsetDateTime::now_utc();

        account.refresh(
            sealed,
            nonce.to_vec(),
            grant.expires_in.map(|expires_in| now + expires_in),
        );

        let updated = ConnectedAccountRepository::new(&mut *self.pool.acquire().await?)
            .update(&account, &expected)
            .await?;

        if !updated {
            self.revoke(
                provider,
                Unlinked {
                    account: account.name,
                    token: tokens.refresh_token,
                },
            )
            .await;

            return self.replaced(user, provider).await;
        }

        Ok(tokens.access_token)
    }

    pub(crate) async fn access_token(
        &self,
        user: Uuid,
        provider: &str,
        refused: Option<&str>,
    ) -> Result<String, Error> {
        let account = self.current(user, provider).await?;

        if let Some(tokens) = self.tokens(&account)
            && tokens.usable(account.fresh(OffsetDateTime::now_utc()), refused)
        {
            return Ok(tokens.access_token);
        }

        let (connections, provider) = (self.clone(), provider.to_owned());
        let refused = refused.map(str::to_owned);

        self.tasks
            .spawn(async move {
                connections
                    .refresh(user, &provider, refused.as_deref())
                    .await
            })
            .await?
    }
}
