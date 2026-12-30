use serde::Deserialize;

use super::{domain::Hit, error::Failure, service::checked};
use crate::config::ProviderSettings;

#[derive(Deserialize)]
struct Page {
    title: String,
    url: String,
    #[serde(default)]
    content: String,
}

/// Where the self-hosted `SearXNG` is.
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
