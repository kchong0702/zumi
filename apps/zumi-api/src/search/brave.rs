use reqwest::header::ACCEPT;
use secrecy::ExposeSecret;
use serde::Deserialize;

use super::{domain::Hit, error::Failure, service::checked};
use crate::config::ProviderSettings;

#[derive(Deserialize)]
struct Page {
    title: String,
    url: String,
    #[serde(default)]
    description: String,
}

#[derive(Deserialize)]
struct Web {
    results: Vec<Page>,
}

/// Where Brave is and its key.
#[derive(Deserialize)]
struct Answer {
    web: Option<Web>,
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
        http.get(format!("{}/res/v1/web/search", config.url))
            .header("X-Subscription-Token", config.api_key.expose_secret())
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
