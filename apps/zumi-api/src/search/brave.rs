use reqwest::header::ACCEPT;
use serde::Deserialize;

use super::{Hit, checked, error::Failure};

/// Where Brave is and its key.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Brave {
    pub url: String,
    /// Brave is skipped while this is empty.
    #[serde(default)]
    pub api_key: String,
}

#[derive(Deserialize)]
struct Answer {
    web: Option<Web>,
}

#[derive(Deserialize)]
struct Web {
    results: Vec<Page>,
}

#[derive(Deserialize)]
struct Page {
    title: String,
    url: String,
    #[serde(default)]
    description: String,
}

pub(super) async fn search(
    http: &reqwest::Client,
    config: &Brave,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    if config.api_key.is_empty() {
        return Err(Failure::NoKey);
    }
    let answer: Answer = checked(
        http.get(format!("{}/res/v1/web/search", config.url))
            .header("X-Subscription-Token", &config.api_key)
            .header(ACCEPT, "application/json")
            .query(&[("q", query), ("count", &count.to_string())]),
    )
    .await?;
    Ok(answer
        .web
        .map_or_default(|web| web.results)
        .into_iter()
        .map(|page| Hit::new(page.title, page.url, page.description))
        .collect())
}
