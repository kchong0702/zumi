use std::sync::Arc;

use axum_keycloak_auth::{
    instance::{KeycloakAuthInstance, KeycloakConfig},
    layer::KeycloakAuthLayer,
    validation::{Algorithm, ValidationPolicy},
};
use serde::Deserialize;
use serde_json::Value;
use uuid::Uuid;

use crate::{AccessToken, Config, ConfigError, ExchangeError, User, VerifyError};

const TOKEN_EXCHANGE: &str = "urn:ietf:params:oauth:grant-type:token-exchange";
const ACCESS_TOKEN_TYPE: &str = "urn:ietf:params:oauth:token-type:access_token";

type AuthLayer = KeycloakAuthLayer<String, Value>;

#[derive(Deserialize)]
struct TokenResponse {
    access_token: String,
}

fn auth_layer(
    instance: Arc<KeycloakAuthInstance>,
    issuer: &str,
    audience: &str,
) -> Result<AuthLayer, ConfigError> {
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

#[derive(Clone)]
pub struct Keycloak {
    layer: AuthLayer,
    issuer: String,
    http: reqwest::Client,
    token_endpoint: String,
    client_id: String,
    client_secret: String,
}

impl Keycloak {
    /// Starts fetching the realm's keys in the background, so call it inside a Tokio runtime.
    pub fn new(config: Config, http: reqwest::Client) -> Result<Self, ConfigError> {
        let realm_path = format!("realms/{}", config.realm);
        let issuer = format!(
            "{}/{realm_path}",
            config.public_url.as_str().trim_end_matches('/')
        );
        let token_endpoint = format!(
            "{}/{realm_path}/protocol/openid-connect/token",
            config.url.as_str().trim_end_matches('/')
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
            layer: auth_layer(Arc::new(instance), &issuer, &config.client_id)?,
            issuer,
            http,
            token_endpoint,
            client_id: config.client_id,
            client_secret: config.client_secret,
        })
    }

    pub fn for_audience(&self, audience: &str) -> Result<Self, ConfigError> {
        Ok(Self {
            layer: auth_layer(Arc::clone(&self.layer.instance), &self.issuer, audience)?,
            ..self.clone()
        })
    }

    pub async fn verify(&self, token: &str) -> Result<User, VerifyError> {
        let (_, claims) = self.layer.validate_raw_token(token).await?;
        if claims.extra.get("client_id").is_some() {
            return Err(VerifyError::NotAUser);
        }
        let id = Uuid::parse_str(&claims.subject).map_err(|_| VerifyError::NotAUser)?;
        let scopes = claims
            .extra
            .get("scope")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .split_whitespace()
            .map(str::to_owned)
            .collect();
        Ok(User {
            id,
            token: AccessToken(token.to_owned()),
            expires_at: claims.expires_at,
            scopes,
        })
    }

    pub async fn verify_client(&self, token: &str) -> Result<String, VerifyError> {
        let (_, claims) = self.layer.validate_raw_token(token).await?;
        claims
            .extra
            .get("client_id")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .ok_or(VerifyError::NotAClient)
    }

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
                ("grant_type", TOKEN_EXCHANGE),
                ("subject_token", user.token.as_str()),
                ("subject_token_type", ACCESS_TOKEN_TYPE),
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
        let TokenResponse { access_token } = response.json().await?;
        Ok(AccessToken(access_token))
    }
}
