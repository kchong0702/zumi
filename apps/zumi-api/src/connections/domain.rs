use std::time::Duration;

use async_trait::async_trait;
use reqwest::Url;
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;
use uuid::Uuid;

use super::error::ProviderError;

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

#[derive(Serialize, Deserialize)]
pub(super) struct Tokens {
    pub(super) access_token: String,
    pub(super) refresh_token: Option<String>,
}

impl Tokens {
    pub(super) fn usable(&self, fresh: bool, refused: Option<&str>) -> bool {
        (fresh || self.refresh_token.is_none()) && refused != Some(self.access_token.as_str())
    }
}

pub(crate) struct Account {
    pub(crate) user_id: Uuid,
    pub(crate) provider: String,
    pub(crate) name: String,
    pub(crate) scopes: Vec<String>,
    pub(crate) tokens: Vec<u8>,
    pub(crate) nonce: Vec<u8>,
    pub(crate) expires_at: Option<OffsetDateTime>,
    pub(crate) reconnect_needed: bool,
}

impl Account {
    pub(super) fn fresh(&self, now: OffsetDateTime) -> bool {
        self.expires_at
            .is_none_or(|expires_at| expires_at > now + Duration::from_secs(60))
    }

    pub(super) fn reconnect(&mut self) {
        self.reconnect_needed = true;
    }

    pub(super) fn refresh(
        &mut self,
        tokens: Vec<u8>,
        nonce: Vec<u8>,
        expires_at: Option<OffsetDateTime>,
    ) {
        self.tokens = tokens;
        self.nonce = nonce;
        self.expires_at = expires_at;
    }
}

#[derive(Clone)]
pub(crate) struct Unlinked {
    pub(crate) account: String,
    pub(super) token: Option<String>,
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

pub(super) fn owner(user: Uuid, provider: &str) -> Vec<u8> {
    [user.as_bytes(), provider.as_bytes()].concat()
}
