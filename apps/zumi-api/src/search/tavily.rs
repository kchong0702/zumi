use secrecy::ExposeSecret;
use serde::Deserialize;
use serde_json::json;

use super::{domain::Hit, error::Failure, service::checked};
use crate::config::ProviderSettings;

#[derive(Deserialize)]
struct Page {
    title: String,
    url: String,
    #[serde(default)]
    content: String,
}

/// Where Tavily is and its key.
#[derive(Deserialize)]
struct Answer {
    results: Vec<Page>,
}

pub(super) async fn search(
    http: &reqwest::Client,
    config: &ProviderSettings,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    if config.api_key.expose_secret().is_empty() {
        return Err(Failure::NoKey);
    }

    let answer: Answer = checked(
        http.post(format!("{}/search", config.url))
            .bearer_auth(config.api_key.expose_secret())
            .json(&json!({
                "query": query,
                "max_results": count,
                "search_depth": "basic",
                "include_answer": false,
                "include_raw_content": false,
            })),
    )
    .await?;

    Ok(answer
        .results
        .into_iter()
        .map(|page| Hit::new(page.title, page.url, page.content))
        .collect())
}
