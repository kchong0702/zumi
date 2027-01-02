use std::{sync::Arc, time::Duration};

use aes_gcm::{
    Aes256Gcm, KeyInit, Nonce,
    aead::{Aead, Payload},
};
use base64::{Engine, prelude::BASE64_URL_SAFE_NO_PAD};
use keycloak_auth::{Keycloak, User};
use sqlx::PgPool;
use time::OffsetDateTime;
use uuid::Uuid;

use crate::config;

use super::{
    domain::{SealedToken, Session, digest},
    error::Error,
    keycloak::{Broker, Tokens},
    repository::{OfflineTokenRepository, RunGrantRepository, SessionRepository},
};

pub(crate) struct Auth {
    pub(crate) keycloak: Arc<Keycloak>,
    pub(crate) broker: Broker,
    pub(crate) sessions: SessionRepository,
    pub(crate) offline_tokens: OfflineTokenRepository,
    pub(crate) run_grants: RunGrantRepository,
    cipher: Aes256Gcm,
    pub(crate) app_scope: String,
    pub(crate) session_idle: Duration,
    pub(crate) runs: config::Runs,
}

impl Auth {
    pub(crate) fn new(
        keycloak: Arc<Keycloak>,
        pool: PgPool,
        http: reqwest::Client,
        endpoint: String,
        sign_in: config::SignIn,
        runs: config::Runs,
    ) -> Self {
        Self {
            keycloak,
            broker: Broker {
                http,
                endpoint,
                client_id: sign_in.client_id,
                client_secret: sign_in.client_secret,
            },
            sessions: SessionRepository::new(pool.clone()),
            offline_tokens: OfflineTokenRepository::new(pool.clone()),
            run_grants: RunGrantRepository::new(pool),
            cipher: Aes256Gcm::new(&sign_in.offline_token_encryption_key.0.into()),
            app_scope: sign_in.app_scope,
            session_idle: sign_in.session_idle,
            runs,
        }
    }

    fn seal(&self, user: Uuid, offline_token: &str) -> Result<SealedToken, Error> {
        let nonce: [u8; 12] = rand::random();

        let ciphertext = self
            .cipher
            .encrypt(
                &Nonce::from(nonce),
                Payload {
                    msg: offline_token.as_bytes(),
                    aad: user.as_bytes(),
                },
            )
            .map_err(|_| Error::Seal)?;

        Ok(SealedToken {
            ciphertext,
            nonce: nonce.to_vec(),
        })
    }

    pub(crate) fn open(&self, user: Uuid, sealed: &SealedToken) -> Option<String> {
        let opened = <[u8; 12]>::try_from(sealed.nonce.as_slice())
            .ok()
            .and_then(|nonce| {
                self.cipher
                    .decrypt(
                        &Nonce::from(nonce),
                        Payload {
                            msg: &sealed.ciphertext,
                            aad: user.as_bytes(),
                        },
                    )
                    .ok()
            })
            .and_then(|plain| String::from_utf8(plain).ok());

        if opened.is_none() {
            tracing::error!(%user, "an offline token could not be decrypted");
        }

        opened
    }

    pub(crate) async fn check_run(&self, run: Uuid, user: Uuid) -> Result<(), Error> {
        match self
            .run_grants
            .find_active(run, user, self.runs.max_age)
            .await?
        {
            Some(true) => Ok(()),
            Some(false) => Err(Error::RunEnded),
            None => Err(Error::NotFound),
        }
    }

    pub(crate) async fn keep(&self, user: Uuid, stored: &[u8], refreshed: Option<&str>) {
        let Some(refreshed) = refreshed else {
            return;
        };

        let Ok(offline_token) = self.seal(user, refreshed) else {
            tracing::error!(%user, "a refreshed offline token could not be encrypted");
            return;
        };

        if let Err(error) = self
            .offline_tokens
            .update(user, &offline_token, stored)
            .await
        {
            tracing::warn!(%error, %user, "a refreshed offline token could not be stored");
        }
    }

    pub(crate) async fn keep_sign_in(
        &self,
        scope: &str,
        offline_token: &str,
    ) -> Result<(String, Tokens), Error> {
        let granted: Vec<&str> = scope.split_whitespace().collect();

        if !self
            .runs
            .scopes
            .iter()
            .map(String::as_str)
            .chain(["offline_access"])
            .all(|scope| granted.contains(&scope))
        {
            return Err(Error::CodeRefused);
        }

        let app = self
            .broker
            .refresh(offline_token, &self.app_scope)
            .await
            .map_err(|error| error.refused_as(Error::CodeRefused))?;

        let user = self
            .keycloak
            .verify(&app.access_token)
            .await
            .map_err(Error::AppToken)?
            .id;

        let session_token = BASE64_URL_SAFE_NO_PAD.encode(rand::random::<[u8; 32]>());

        let now = OffsetDateTime::now_utc();

        let session = Session {
            user_id: user,
            token_hash: digest(&session_token),
            last_used_at: now,
            expires_at: now + self.session_idle,
            offline_token: self.seal(user, offline_token)?,
        };

        let replaced = self.sessions.insert(&session).await?;

        if let Some(replaced) = replaced.and_then(|token| self.open(user, &token))
            && let Err(error) = self.broker.revoke(&replaced).await
        {
            tracing::warn!(%error, %user, "the replaced offline token could not be revoked");
        }

        Ok((session_token, app))
    }

    pub(crate) async fn user(&self, id: Uuid) -> Result<User, Error> {
        let stored = self
            .offline_tokens
            .find_by_user(id)
            .await?
            .ok_or(Error::SignInNeeded)?;

        let offline_token = self.open(id, &stored).ok_or(Error::AccessEnded)?;

        let app = self
            .broker
            .refresh(&offline_token, &self.app_scope)
            .await
            .map_err(|error| error.refused_as(Error::AccessEnded))?;

        self.keep(id, &stored.ciphertext, app.refresh_token.as_deref())
            .await;

        self.keycloak
            .verify(&app.access_token)
            .await
            .map_err(Error::AppToken)
    }
}
