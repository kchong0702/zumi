use std::{
    collections::{BTreeMap, HashMap},
    sync::Arc,
};

use sqlx::{PgConnection, PgPool};
use time::OffsetDateTime;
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
        let (Some(adapter), Some(refresh_token)) =
            (self.provider(provider), unlinked.refresh_token)
        else {
            return;
        };

        let used: Result<_, sqlx::Error> = async {
            let mut connection = self.pool.acquire().await?;

            ConnectedAccountRepository::new(&mut connection)
                .find_by_account(provider, &unlinked.account)
                .await
        }
        .await;

        match used {
            Ok(Some(_)) => {}
            Ok(None) => {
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

        let account = Account {
            user_id: user,
            provider: provider.to_owned(),
            name: linked.account,
            scopes: linked.scopes,
            tokens,
            nonce: nonce.to_vec(),
            expires_at: OffsetDateTime::now_utc() + linked.grant.expires_in,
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
            refresh_token: self.tokens(&deleted).map(|tokens| tokens.refresh_token),
            account: deleted.name,
        }))
    }

    pub(crate) async fn access_token(
        &self,
        user: Uuid,
        provider: &str,
        refused: Option<&str>,
    ) -> Result<String, Error> {
        let mut transaction = self.pool.begin().await?;
        let mut accounts = ConnectedAccountRepository::new(&mut transaction);

        let mut account = accounts
            .find(user, provider)
            .await?
            .filter(|account| !account.reconnect_needed)
            .ok_or(Error::ReconnectNeeded)?;

        let now = OffsetDateTime::now_utc();

        let refreshed = match self.tokens(&account) {
            Some(tokens) if account.fresh(now) && refused != Some(tokens.access_token.as_str()) => {
                return Ok(tokens.access_token);
            }
            Some(tokens) => match self.ready(provider)?.refresh(&tokens.refresh_token).await {
                Ok(grant) => Some((grant, tokens.refresh_token)),
                Err(ProviderError::Refused) => None,
                Err(error) => return Err(Error::Provider(error)),
            },
            None => None,
        };

        let expected = account.nonce.clone();

        let Some((grant, refresh_token)) = refreshed else {
            account.reconnect();
            accounts.update(&account, &expected).await?;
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

        account.refresh(sealed, nonce.to_vec(), now + grant.expires_in);
        accounts.update(&account, &expected).await?;
        transaction.commit().await?;

        Ok(tokens.access_token)
    }
}
