use serde::Deserialize;

use super::{Hit, checked, error::Failure};

/// Where the self-hosted `SearXNG` is.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Searxng {
    /// `SearXNG` is skipped while this is empty.
    #[serde(default)]
    pub url: String,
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
    config: &Searxng,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    if config.url.is_empty() {
        return Err(Failure::NoUrl);
    }
    let answer: Answer = checked(
        http.get(format!("{}/search", config.url))
            .query(&[("q", query), ("format", "json")]),
    )
    .await?;
    if answer.results.is_empty() {
        return Err(Failure::NoResults);
    }
    Ok(answer
        .results
        .into_iter()
        .take(count.into())
        .map(|page| Hit::new(page.title, page.url, page.content))
        .collect())
}
