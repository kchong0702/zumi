mod error;
mod google;

use std::{
    collections::{BTreeMap, HashMap},
    sync::Arc,
    time::Duration,
};

use async_trait::async_trait;
use reqwest::Url;
use serde::{Deserialize, Serialize};
use sqlx::{PgConnection, PgPool};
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
    /// The new refresh token, when the provider issued one.
    pub refresh_token: Option<String>,
    pub expires_in: Duration,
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

    async fn revoke(&self, refresh_token: &str) -> Result<(), ProviderError>;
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
    refresh_token: String,
}

struct Stored {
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

pub(crate) struct Unlinked {
    pub(crate) account: String,
    refresh_token: Option<String>,
}

fn owner(user: Uuid, provider: &str) -> Vec<u8> {
    [user.as_bytes(), provider.as_bytes()].concat()
}

#[derive(Clone)]
pub(crate) struct Connections {
    pool: PgPool,
    vault: Vault,
    providers: Arc<BTreeMap<&'static str, Arc<dyn Provider>>>,
}

impl Connections {
    pub(crate) fn new(pool: PgPool, vault: Vault, providers: Vec<Arc<dyn Provider>>) -> Self {
        Self {
            pool,
            vault,
            providers: Arc::new(
                providers
                    .into_iter()
                    .map(|provider| (provider.id(), provider))
                    .collect(),
            ),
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
        let (Some(adapter), Some(refresh_token)) =
            (self.provider(provider), unlinked.refresh_token)
        else {
            return;
        };

        let used = sqlx::query_scalar!(
            r#"
                SELECT EXISTS (
                    SELECT 1 FROM connected_accounts WHERE provider = $1 AND account = $2
                ) AS "used!"
            "#,
            provider,
            unlinked.account
        )
        .fetch_one(&self.pool)
        .await;

        match used {
            Ok(true) => {}
            Ok(false) => {
                if let Err(error) = adapter.revoke(&refresh_token).await {
                    tracing::warn!(%error, provider, "a connected account could not be revoked");
                }
            }
            Err(error) => {
                tracing::warn!(%error, provider, "a connected account was not revoked");
            }
        }
    }

    pub(crate) async fn discard(&self, provider: &str, linked: Linked) {
        self.revoke(
            provider,
            Unlinked {
                account: linked.account,
                refresh_token: linked.grant.refresh_token,
            },
        )
        .await;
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

        self.discard(provider, linked).await;

        Err(Error::NotGranted)
    }

    pub(crate) async fn link(
        &self,
        transaction: &mut PgConnection,
        user: Uuid,
        provider: &str,
        linked: Linked,
    ) -> Result<(), Error> {
        let Some(refresh_token) = linked.grant.refresh_token else {
            return Err(Error::Provider(ProviderError::Failed(
                "the answer has no refresh token".to_owned(),
            )));
        };

        let (tokens, nonce) = self.vault.seal(
            &owner(user, provider),
            &serde_json::to_string(&Tokens {
                access_token: linked.grant.access_token,
                refresh_token,
            })?,
        )?;

        sqlx::query!(
            "INSERT INTO connected_accounts \
             (user_id, provider, account, scopes, tokens, nonce, expires_at) \
             VALUES ($1, $2, $3, $4, $5, $6, now() + $7)",
            user,
            provider,
            linked.account,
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
            refresh_token: self
                .tokens(user, provider, &deleted.tokens, &deleted.nonce)
                .map(|tokens| tokens.refresh_token),
        }))
    }

    pub(crate) async fn access_token(
        &self,
        user: Uuid,
        provider: &str,
        refused: Option<&str>,
    ) -> Result<String, Error> {
        let mut transaction = self.pool.begin().await?;

        let stored: Stored = sqlx::query_as!(
            Stored,
            r#"
                SELECT tokens, nonce, expires_at > now() + interval '1 minute' AS "fresh!",
                    reconnect_needed
                FROM connected_accounts
                WHERE user_id = $1 AND provider = $2 FOR UPDATE
            "#,
            user,
            provider
        )
        .fetch_optional(&mut *transaction)
        .await?
        .filter(|stored| !stored.reconnect_needed)
        .ok_or(Error::ReconnectNeeded)?;

        let refreshed = match self.tokens(user, provider, &stored.tokens, &stored.nonce) {
            Some(tokens) if stored.fresh && refused != Some(tokens.access_token.as_str()) => {
                return Ok(tokens.access_token);
            }
            Some(tokens) => match self.ready(provider)?.refresh(&tokens.refresh_token).await {
                Ok(grant) => Some((grant, tokens.refresh_token)),
                Err(ProviderError::Refused) => None,
                Err(error) => return Err(Error::Provider(error)),
            },
            None => None,
        };

        let Some((grant, refresh_token)) = refreshed else {
            sqlx::query!(
                "UPDATE connected_accounts SET reconnect_needed = true \
                 WHERE user_id = $1 AND provider = $2",
                user,
                provider
            )
            .execute(&mut *transaction)
            .await?;

            transaction.commit().await?;
            return Err(Error::ReconnectNeeded);
        };

        let tokens = Tokens {
            access_token: grant.access_token,
            refresh_token: grant.refresh_token.unwrap_or(refresh_token),
        };

        let (sealed, nonce) = self
            .vault
            .seal(&owner(user, provider), &serde_json::to_string(&tokens)?)?;

        sqlx::query!(
            "UPDATE connected_accounts SET tokens = $3, nonce = $4, expires_at = now() + $5 \
             WHERE user_id = $1 AND provider = $2",
            user,
            provider,
            sealed,
            nonce.as_slice(),
            grant.expires_in as _
        )
        .execute(&mut *transaction)
        .await?;

        transaction.commit().await?;

        Ok(tokens.access_token)
    }
}
