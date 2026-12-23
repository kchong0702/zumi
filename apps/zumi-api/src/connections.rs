mod error;
mod google;

use std::{
    collections::{BTreeMap, HashMap},
    sync::{Arc, Mutex, PoisonError},
    time::Duration,
};

use async_trait::async_trait;
use reqwest::Url;
use serde::{Deserialize, Serialize};
use sqlx::{PgConnection, PgPool};
use tokio_util::task::TaskTracker;
use uuid::Uuid;

use crate::{config, vault::Vault};

pub(crate) use error::Error;
pub use error::ProviderError;

use google::Google;

/// What the app sends to get a provider's consent page.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Consent {
    pub redirect_uri: String,
    pub code_challenge: String,
    pub state: String,
}

/// What the app got back from the consent page, and the verifier of its challenge.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Authorization {
    pub code: String,
    pub code_verifier: String,
    pub redirect_uri: String,
}

/// The tokens a provider issued.
pub struct Grant {
    pub access_token: String,
    /// The new refresh token, when the provider issued one. An account without any uses its
    /// access token until the provider refuses it.
    pub refresh_token: Option<String>,
    /// How long the access token lasts, when the provider says.
    pub expires_in: Option<Duration>,
}

/// What a user's consent gave.
pub struct Linked {
    /// The account's name for the user, such as its email address.
    pub account: String,
    pub scopes: Vec<String>,
    pub grant: Grant,
}

/// A company whose accounts users connect. An adapter holds only what differs between them.
#[async_trait]
pub trait Provider: Send + Sync {
    /// The id the catalog's items name it by, such as `google`.
    fn id(&self) -> &'static str;

    fn name(&self) -> &'static str;

    /// Whether this Zumi has the provider's client id and secret.
    fn is_set_up(&self) -> bool;

    fn consent_url(&self, scopes: &[String], consent: &Consent) -> Url;

    async fn redeem(&self, authorization: &Authorization) -> Result<Linked, ProviderError>;

    async fn refresh(&self, refresh_token: &str) -> Result<Grant, ProviderError>;

    /// Ends the refresh token, or the access token of an account without one.
    async fn revoke(&self, token: &str) -> Result<(), ProviderError>;

    /// Whether revoking one token ends every token this Zumi has for the account.
    fn revokes_the_account(&self) -> bool;
}

/// The providers users can connect.
///
/// # Errors
///
/// Fails when the HTTP client can't be built.
pub fn providers(config: &config::Connections) -> Result<Vec<Arc<dyn Provider>>, reqwest::Error> {
    let http = reqwest::Client::builder().timeout(config.timeout).build()?;

    Ok(vec![Arc::new(Google::new(http, config.google.clone()))])
}

#[derive(Serialize, Deserialize)]
struct Tokens {
    access_token: String,
    refresh_token: Option<String>,
}

impl Tokens {
    fn usable(&self, fresh: bool, refused: Option<&str>) -> bool {
        (fresh || self.refresh_token.is_none()) && refused != Some(self.access_token.as_str())
    }
}

struct Stored {
    account: String,
    tokens: Vec<u8>,
    nonce: Vec<u8>,
    fresh: bool,
    reconnect_needed: bool,
}

pub(crate) struct Account {
    pub(crate) provider: String,
    pub(crate) name: String,
    pub(crate) scopes: Vec<String>,
    pub(crate) reconnect_needed: bool,
}

#[derive(Clone)]
pub(crate) struct Unlinked {
    pub(crate) account: String,
    token: Option<String>,
}

impl From<&Linked> for Unlinked {
    fn from(linked: &Linked) -> Self {
        let grant = &linked.grant;

        Self {
            account: linked.account.clone(),
            token: Some(
                grant
                    .refresh_token
                    .as_ref()
                    .unwrap_or(&grant.access_token)
                    .clone(),
            ),
        }
    }
}

type Refreshing = HashMap<(Uuid, String), Arc<tokio::sync::Mutex<()>>>;

fn owner(user: Uuid, provider: &str) -> Vec<u8> {
    [user.as_bytes(), provider.as_bytes()].concat()
}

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

    fn tokens(&self, user: Uuid, provider: &str, sealed: &[u8], nonce: &[u8]) -> Option<Tokens> {
        let tokens = self
            .vault
            .open(&owner(user, provider), sealed, nonce)
            .and_then(|tokens| serde_json::from_str(&tokens).ok());

        if tokens.is_none() {
            tracing::error!(%user, provider, "a connected account's tokens could not be decrypted");
        }

        tokens
    }

    pub(crate) async fn accounts(&self, user: Uuid) -> Result<HashMap<String, Account>, Error> {
        let accounts = sqlx::query_as!(
            Account,
            "SELECT provider, account AS name, scopes, reconnect_needed FROM connected_accounts \
             WHERE user_id = $1",
            user
        )
        .fetch_all(&self.pool)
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

        let used = if adapter.revokes_the_account() {
            sqlx::query_scalar!(
                r#"
                    SELECT EXISTS (
                        SELECT 1 FROM connected_accounts WHERE provider = $1 AND account = $2
                    ) AS "used!"
                "#,
                provider,
                unlinked.account
            )
            .fetch_one(&self.pool)
            .await
        } else {
            Ok(false)
        };

        match used {
            Ok(true) => {}
            Ok(false) => {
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

        sqlx::query!(
            "INSERT INTO connected_accounts \
             (user_id, provider, account, scopes, tokens, nonce, expires_at) \
             VALUES ($1, $2, $3, $4, $5, $6, now() + $7)",
            user,
            provider,
            &linked.account,
            &linked.scopes,
            tokens,
            nonce.as_slice(),
            linked.grant.expires_in as _
        )
        .execute(transaction)
        .await?;

        Ok(())
    }

    pub(crate) async fn unlink(
        &self,
        transaction: &mut PgConnection,
        user: Uuid,
        provider: &str,
    ) -> Result<Option<Unlinked>, Error> {
        let deleted = sqlx::query!(
            "DELETE FROM connected_accounts WHERE user_id = $1 AND provider = $2 \
             RETURNING account, tokens, nonce",
            user,
            provider
        )
        .fetch_optional(transaction)
        .await?;

        Ok(deleted.map(|deleted| Unlinked {
            account: deleted.account,
            token: self
                .tokens(user, provider, &deleted.tokens, &deleted.nonce)
                .map(|tokens| tokens.refresh_token.unwrap_or(tokens.access_token)),
        }))
    }

    async fn current(&self, user: Uuid, provider: &str) -> Result<Stored, Error> {
        sqlx::query_as!(
            Stored,
            r#"
                SELECT account, tokens, nonce, reconnect_needed,
                    coalesce(expires_at > now() + interval '1 minute', true) AS "fresh!"
                FROM connected_accounts WHERE user_id = $1 AND provider = $2
            "#,
            user,
            provider
        )
        .fetch_optional(&self.pool)
        .await?
        .filter(|stored| !stored.reconnect_needed)
        .ok_or(Error::ReconnectNeeded)
    }

    async fn replaced(&self, user: Uuid, provider: &str) -> Result<String, Error> {
        let stored = self.current(user, provider).await?;

        self.tokens(user, provider, &stored.tokens, &stored.nonce)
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
        let stored = self.current(user, provider).await?;
        let tokens = self.tokens(user, provider, &stored.tokens, &stored.nonce);

        if let Some(tokens) = &tokens
            && tokens.usable(stored.fresh, refused)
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

        let Some((grant, refresh_token)) = refreshed else {
            let marked = sqlx::query!(
                "UPDATE connected_accounts SET reconnect_needed = true \
                 WHERE user_id = $1 AND provider = $2 AND nonce = $3",
                user,
                provider,
                stored.nonce
            )
            .execute(&self.pool)
            .await?;

            if marked.rows_affected() == 0 {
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

        let updated = sqlx::query!(
            "UPDATE connected_accounts SET tokens = $3, nonce = $4, expires_at = now() + $5 \
             WHERE user_id = $1 AND provider = $2 AND nonce = $6",
            user,
            provider,
            sealed,
            nonce.as_slice(),
            grant.expires_in as _,
            stored.nonce
        )
        .execute(&self.pool)
        .await?;

        if updated.rows_affected() == 0 {
            self.revoke(
                provider,
                Unlinked {
                    account: stored.account,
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
        let stored = self.current(user, provider).await?;

        if let Some(tokens) = self.tokens(user, provider, &stored.tokens, &stored.nonce)
            && tokens.usable(stored.fresh, refused)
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
