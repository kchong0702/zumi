use std::time::Duration;

use secrecy::SecretString;
use serde::{Deserialize, Serialize};
use validator::{Validate, ValidationError};

use super::validation::validate_positive;

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Provider {
    Exa,
    Tavily,
    Brave,
    Searxng,
    PublicSites,
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Exa {
    #[validate(url(message = "must be a URL"))]
    pub url: String,
    #[serde(default)]
    pub api_key: SecretString,
    #[validate(range(min = 1, message = "must be positive"))]
    pub highlight_chars: usize,
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Tavily {
    #[validate(url(message = "must be a URL"))]
    pub url: String,
    #[serde(default)]
    pub api_key: SecretString,
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Brave {
    #[validate(url(message = "must be a URL"))]
    pub url: String,
    #[serde(default)]
    pub api_key: SecretString,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Searxng {
    #[serde(default)]
    pub url: String,
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct PublicSites {
    #[validate(url(message = "must be a URL"))]
    pub openalex_url: String,
    #[validate(url(message = "must be a URL"))]
    pub arxiv_url: String,
    #[validate(url(message = "must be a URL"))]
    pub github_url: String,
    #[validate(url(message = "must be a URL"))]
    pub wikipedia_url: String,
    #[validate(url(message = "must be a URL"))]
    pub stack_exchange_url: String,
}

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
    pub depth: u8,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_chars: usize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub timeout: Duration,
}

fn validate_search(search: &Search) -> Result<(), ValidationError> {
    if !(1..=search.max_results).contains(&search.default_results) {
        return Err(ValidationError::new("default_results")
            .with_message("default_results must be from 1 to max_results".into()));
    }

    if !(search.max_results..=search.max_provider_results).contains(&search.rerank.depth) {
        return Err(ValidationError::new("depth")
            .with_message("rerank.depth must be from max_results to max_provider_results".into()));
    }

    Ok(())
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
#[validate(schema(function = "validate_search"))]
pub struct Search {
    #[validate(length(
        min = 1,
        message = "must list at least one provider, such as public_sites"
    ))]
    pub priority: Vec<Provider>,
    #[validate(nested)]
    pub exa: Exa,
    #[validate(nested)]
    pub tavily: Tavily,
    #[validate(nested)]
    pub brave: Brave,
    pub searxng: Searxng,
    #[validate(nested)]
    pub public_sites: PublicSites,
    #[validate(nested)]
    pub rerank: Rerank,
    pub default_results: u8,
    pub max_results: u8,
    pub max_provider_results: u8,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_text_chars: usize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub timeout: Duration,
}
