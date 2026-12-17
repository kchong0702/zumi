use serde::Deserialize;
use serde_json::json;

use super::{Hit, checked, error::Failure};

/// Where Tavily is and its key.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Tavily {
    pub url: String,
    /// Tavily is skipped while this is empty.
    #[serde(default)]
    pub api_key: String,
}

#[derive(Deserialize)]
struct Answer {
    results: Vec<Page>,
}

#[derive(Deserialize)]
struct Page {
    title: String,
    url: String,
    #[serde(default)]
    content: String,
}

pub(super) async fn search(
    http: &reqwest::Client,
    config: &Tavily,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    if config.api_key.is_empty() {
        return Err(Failure::NoKey);
    }
    let answer: Answer = checked(
        http.post(format!("{}/search", config.url))
            .bearer_auth(&config.api_key)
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
