use secrecy::ExposeSecret;
use serde::Deserialize;
use serde_json::json;

use super::{domain::Hit, error::Failure, service::checked};
use crate::config::ProviderSettings;

#[derive(Deserialize)]
struct Page {
    title: Option<String>,
    url: String,
    #[serde(default)]
    highlights: Vec<String>,
}

/// Where Exa is, its key, and how much highlight text it returns for each result.
#[derive(Deserialize)]
struct Answer {
    results: Vec<Page>,
}

pub(super) async fn search(
    http: &reqwest::Client,
    config: &ProviderSettings,
    query: &str,
    count: u8,
    highlight_chars: usize,
) -> Result<Vec<Hit>, Failure> {
    if config.api_key.expose_secret().is_empty() {
        return Err(Failure::NoKey);
    }

    let answer: Answer = checked(
        http.post(format!("{}/search", config.url))
            .header("x-api-key", config.api_key.expose_secret())
            .json(&json!({
                "query": query,
                "type": "auto",
                "numResults": count,
                "contents": { "highlights": { "maxCharacters": highlight_chars } },
            })),
    )
    .await?;

    Ok(answer
        .results
        .into_iter()
        .map(|page| {
            Hit::new(
                page.title.unwrap_or_else(|| page.url.clone()),
                page.url,
                page.highlights.join(" [...] "),
            )
        })
        .collect())
}
