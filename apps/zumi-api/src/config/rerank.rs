use std::time::Duration;

use secrecy::SecretString;
use serde::Deserialize;
use validator::{Validate, ValidationError};

use super::validation::validate_positive;

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RerankApi {
    Tei,
    Cohere,
}

fn validate_rerank(rerank: &Rerank) -> Result<(), ValidationError> {
    if matches!(rerank.api, RerankApi::Cohere) && rerank.model.is_empty() {
        return Err(ValidationError::new("model")
            .with_message("model must be set for the cohere API".into()));
    }

    Ok(())
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
#[validate(schema(function = "validate_rerank"))]
pub struct Rerank {
    #[serde(default)]
    pub url: String,
    pub api: RerankApi,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub api_key: SecretString,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_chars: usize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub timeout: Duration,
}
