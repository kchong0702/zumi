pub mod error;
pub mod token;

use std::sync::Arc;

use axum_keycloak_auth::{
    instance::{KeycloakAuthInstance, KeycloakConfig},
    layer::KeycloakAuthLayer,
    validation::{Algorithm, ValidationPolicy},
};
use serde_json::Value;

use crate::{Config, ConfigError};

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
    pub(crate) http: reqwest::Client,
    pub(crate) token_endpoint: String,
    pub(crate) client_id: String,
    pub(crate) client_secret: String,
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
}
