use serde::Deserialize;
use serde_json::json;

use super::{Hit, checked, error::Failure};

/// Where Exa is, its key, and how much highlight text it returns for each result.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Exa {
    pub url: String,
    /// Exa is skipped while this is empty.
    #[serde(default)]
    pub api_key: String,
    /// Most characters of highlights Exa returns for each result.
    pub highlight_chars: usize,
}

#[derive(Deserialize)]
struct Answer {
    results: Vec<Page>,
}

#[derive(Deserialize)]
struct Page {
    title: Option<String>,
    url: String,
    #[serde(default)]
    highlights: Vec<String>,
}

pub(super) async fn search(
    http: &reqwest::Client,
    config: &Exa,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    if config.api_key.is_empty() {
        return Err(Failure::NoKey);
    }
    let answer: Answer = checked(
        http.post(format!("{}/search", config.url))
            .header("x-api-key", &config.api_key)
            .json(&json!({
                "query": query,
                "type": "auto",
                "numResults": count,
                "contents": { "highlights": { "maxCharacters": config.highlight_chars } },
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
