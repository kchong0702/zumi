mod client_token;
pub mod error;
mod exchange;
pub mod token;

use std::sync::{Arc, Mutex};

use axum_keycloak_auth::{
    instance::{KeycloakAuthInstance, KeycloakConfig},
    layer::KeycloakAuthLayer,
    validation::{Algorithm, ValidationPolicy},
};
use secrecy::SecretString;
use serde_json::Value;

use crate::{Config, ConfigError, keycloak::client_token::CachedToken};

pub(crate) type AuthLayer = KeycloakAuthLayer<String, Value>;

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
    pub(crate) layer: AuthLayer,
    issuer: String,
    http: reqwest::Client,
    token_endpoint: String,
    client_id: String,
    client_secret: SecretString,
    client_token: Arc<Mutex<Option<CachedToken>>>,
}

impl Keycloak {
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
            client_token: Arc::default(),
        })
    }

    pub fn with_audience(&self, audience: &str) -> Result<Self, ConfigError> {
        Ok(Self {
            layer: auth_layer(Arc::clone(&self.layer.instance), &self.issuer, audience)?,
            ..self.clone()
        })
    }
}
