mod error;

use std::{fmt, sync::Arc};

use axum::{
    extract::{FromRef, FromRequestParts},
    http::{header::AUTHORIZATION, request::Parts},
};
use axum_keycloak_auth::{
    instance::{KeycloakAuthInstance, KeycloakConfig},
    layer::KeycloakAuthLayer,
    validation::{Algorithm, ValidationPolicy},
};
use serde::Deserialize;
use time::OffsetDateTime;
use url::Url;
use uuid::Uuid;

pub use error::{ConfigError, ExchangeError, VerifyError};

/// Where Keycloak is and which client this service is.
#[derive(Deserialize)]
pub struct Config {
    /// Keycloak's base URL as this service reaches it.
    pub url: Url,
    /// Keycloak's public base URL, named by `<public_url>/realms/<realm>` as every token's issuer.
    pub public_url: Url,
    pub realm: String,
    /// This service's client: incoming tokens need it as audience, and it exchanges as it.
    pub client_id: String,
    pub client_secret: String,
}

impl fmt::Debug for Config {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Config")
            .field("url", &self.url)
            .field("public_url", &self.public_url)
            .field("realm", &self.realm)
            .field("client_id", &self.client_id)
            .finish_non_exhaustive()
    }
}

/// A bearer token that never prints its value.
#[derive(Clone)]
pub struct AccessToken(String);

impl AccessToken {
    /// The token to send as a bearer credential.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for AccessToken {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("AccessToken(..)")
    }
}

/// A verified user and the token that proved it.
#[derive(Debug, Clone)]
pub struct User {
    pub id: Uuid,
    pub token: AccessToken,
    /// When the token expires, from its `exp` claim.
    pub expires_at: OffsetDateTime,
    /// The scopes in the token's `scope` claim, such as `openid` and `search`.
    pub scopes: Vec<String>,
}

#[derive(Deserialize)]
struct TokenResponse {
    access_token: String,
}

fn layer(
    instance: Arc<KeycloakAuthInstance>,
    issuer: &str,
    audience: &str,
) -> Result<KeycloakAuthLayer<String, serde_json::Value>, ConfigError> {
    let policy = ValidationPolicy::strict()
        .expected_issuers([issuer.to_owned()])
        .expected_audiences([audience.to_owned()])
        .allowed_algorithms([Algorithm::RS256])
        .build()?;
    Ok(KeycloakAuthLayer::builder()
        .instance(instance)
        .expected_audiences(vec![])
        .validation_policy(policy)
        .build())
}

/// Verifies Keycloak access tokens and exchanges them for tokens aimed at another service.
pub struct Keycloak {
    layer: KeycloakAuthLayer<String, serde_json::Value>,
    issuer: String,
    http: reqwest::Client,
    token_endpoint: String,
    client_id: String,
    client_secret: String,
}

impl Keycloak {
    /// Starts key discovery in the background, so it must run inside a Tokio runtime.
    ///
    /// # Errors
    ///
    /// Fails when `config.url` cannot be a base URL.
    pub fn new(config: Config, http: reqwest::Client) -> Result<Self, ConfigError> {
        let issuer = format!(
            "{}/realms/{}",
            config.public_url.as_str().trim_end_matches('/'),
            config.realm
        );
        let token_endpoint = format!(
            "{}/realms/{}/protocol/openid-connect/token",
            config.url.as_str().trim_end_matches('/'),
            config.realm
        );
        let instance = KeycloakAuthInstance::builder(
            KeycloakConfig::builder()
                .server(config.url)
                .realm(config.realm)
                .build(),
        )
        .http_client(http.clone())
        .build()?;
        Ok(Self {
            layer: layer(Arc::new(instance), &issuer, &config.client_id)?,
            issuer,
            http,
            token_endpoint,
            client_id: config.client_id,
            client_secret: config.client_secret,
        })
    }

    /// A copy that accepts tokens for `audience` instead of `client_id`, sharing the realm's keys.
    ///
    /// # Errors
    ///
    /// Fails when the validation policy can't be built.
    pub fn for_audience(&self, audience: &str) -> Result<Self, ConfigError> {
        Ok(Self {
            layer: layer(Arc::clone(&self.layer.instance), &self.issuer, audience)?,
            issuer: self.issuer.clone(),
            http: self.http.clone(),
            token_endpoint: self.token_endpoint.clone(),
            client_id: self.client_id.clone(),
            client_secret: self.client_secret.clone(),
        })
    }

    /// Checks the token's signature, issuer, audience, expiry and type, and that it was issued to a user.
    ///
    /// # Errors
    ///
    /// Fails when the token is invalid, its `sub` is not a UUID, or it is a service account's.
    pub async fn verify(&self, token: &str) -> Result<User, VerifyError> {
        let (_, verified) = self.layer.validate_raw_token(token).await?;
        if verified.extra.get("client_id").is_some() {
            return Err(VerifyError::NotAUser);
        }
        let id = Uuid::parse_str(&verified.subject).map_err(|_| VerifyError::NotAUser)?;
        Ok(User {
            id,
            token: AccessToken(token.to_owned()),
            expires_at: verified.expires_at,
            scopes: verified
                .extra
                .get("scope")
                .and_then(serde_json::Value::as_str)
                .unwrap_or_default()
                .split_whitespace()
                .map(str::to_owned)
                .collect(),
        })
    }

    /// Checks the token as [`Keycloak::verify`] does, but returns the `client_id` of the service
    /// account it was issued to.
    ///
    /// # Errors
    ///
    /// Fails when the token is invalid or was not issued to a service account.
    pub async fn verify_client(&self, token: &str) -> Result<String, VerifyError> {
        let (_, verified) = self.layer.validate_raw_token(token).await?;
        verified
            .extra
            .get("client_id")
            .and_then(serde_json::Value::as_str)
            .map(str::to_owned)
            .ok_or(VerifyError::NotAClient)
    }

    /// Trades the user's token for one aimed at `audience`, as this service's client.
    ///
    /// # Errors
    ///
    /// Fails when Keycloak refuses the exchange or cannot be reached.
    pub async fn exchange(
        &self,
        user: &User,
        audience: &str,
    ) -> Result<AccessToken, ExchangeError> {
        let response = self
            .http
            .post(&self.token_endpoint)
            .form(&[
                ("client_id", self.client_id.as_str()),
                ("client_secret", self.client_secret.as_str()),
                (
                    "grant_type",
                    "urn:ietf:params:oauth:grant-type:token-exchange",
                ),
                ("subject_token", user.token.as_str()),
                (
                    "subject_token_type",
                    "urn:ietf:params:oauth:token-type:access_token",
                ),
                ("audience", audience),
            ])
            .send()
            .await?;
        let status = response.status();
        if !status.is_success() {
            return Err(ExchangeError::Refused {
                status,
                body: response.text().await?,
            });
        }
        let body: TokenResponse = response.json().await?;
        Ok(AccessToken(body.access_token))
    }
}

impl<S> FromRequestParts<S> for User
where
    S: Send + Sync,
    Arc<Keycloak>: FromRef<S>,
{
    type Rejection = VerifyError;

    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, Self::Rejection> {
        let token = parts
            .headers
            .get(AUTHORIZATION)
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.strip_prefix("Bearer "))
            .ok_or(VerifyError::MissingBearer)?;
        Arc::<Keycloak>::from_ref(state).verify(token).await
    }
}
