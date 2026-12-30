use std::time::Duration;

use async_trait::async_trait;
use reqwest::Url;
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;
use uuid::Uuid;

use super::error::ProviderError;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Consent {
    pub redirect_uri: String,
    pub code_challenge: String,
    pub state: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Authorization {
    pub code: String,
    pub code_verifier: String,
    pub redirect_uri: String,
}

pub struct Grant {
    pub access_token: String,
    pub refresh_token: Option<String>,
    pub expires_in: Option<Duration>,
}

pub struct Linked {
    pub account: String,
    pub scopes: Vec<String>,
    pub grant: Grant,
}

#[async_trait]
pub trait Provider: Send + Sync {
    fn id(&self) -> &'static str;

    fn name(&self) -> &'static str;

    fn is_set_up(&self) -> bool;

    fn consent_url(&self, scopes: &[String], consent: &Consent) -> Url;

    async fn redeem(&self, authorization: &Authorization) -> Result<Linked, ProviderError>;

    async fn refresh(&self, refresh_token: &str) -> Result<Grant, ProviderError>;

    async fn revoke(&self, token: &str) -> Result<(), ProviderError>;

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
