use std::{collections::BTreeMap, time::Duration};

use secrecy::SecretString;
use serde::{Deserialize, Serialize};
use validator::{Validate, ValidateUrl, ValidationError};

use super::validation::validate_positive;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Provider {
    Exa,
    Tavily,
    Brave,
    Searxng,
    PublicSites,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Site {
    Openalex,
    Arxiv,
    Github,
    Wikipedia,
    StackOverflow,
}

fn validate_provider_url(url: &str) -> Result<(), ValidationError> {
    if !url.is_empty() && !url.validate_url() {
        return Err(ValidationError::new("url").with_message("must be a URL or empty".into()));
    }

    Ok(())
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct ProviderSettings {
    #[validate(custom(function = "validate_provider_url"))]
    pub url: String,
    #[serde(default)]
    pub api_key: SecretString,
}

fn validate_public_sites(sites: &BTreeMap<Site, String>) -> Result<(), ValidationError> {
    if !sites.values().all(ValidateUrl::validate_url) {
        return Err(ValidationError::new("url").with_message("must all be URLs".into()));
    }

    Ok(())
}

fn validate_search(search: &Search) -> Result<(), ValidationError> {
    if !(1..=search.max_results).contains(&search.default_results) {
        return Err(ValidationError::new("default_results")
            .with_message("default_results must be from 1 to max_results".into()));
    }

    if !(search.max_results..=search.max_provider_results).contains(&search.rerank_depth) {
        return Err(ValidationError::new("rerank_depth")
            .with_message("rerank_depth must be from max_results to max_provider_results".into()));
    }

    for provider in &search.priority {
        if !matches!(provider, Provider::PublicSites) && !search.providers.contains_key(provider) {
            return Err(ValidationError::new("priority").with_message(
                format!("priority lists {provider:?}, which search.providers does not hold").into(),
            ));
        }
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
    pub providers: BTreeMap<Provider, ProviderSettings>,
    #[validate(custom(function = "validate_public_sites"))]
    pub public_sites: BTreeMap<Site, String>,
    pub default_results: u8,
    pub max_results: u8,
    pub max_provider_results: u8,
    pub rerank_depth: u8,
    #[validate(range(min = 1, message = "must be positive"))]
    pub highlight_chars: usize,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_text_chars: usize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub timeout: Duration,
}
