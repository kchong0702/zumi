use reqwest::header::ACCEPT;
use serde::Deserialize;

use super::{domain::Hit, error::Failure, service::checked};

#[derive(Deserialize)]
struct GithubRepository {
    full_name: String,
    html_url: String,
    description: Option<String>,
}

#[derive(Deserialize)]
struct GithubAnswer {
    items: Vec<GithubRepository>,
}

pub(super) async fn search(
    http: &reqwest::Client,
    url: &str,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: GithubAnswer = checked(
        http.get(format!("{url}/search/repositories"))
            .header(ACCEPT, "application/vnd.github+json")
            .query(&[("q", query), ("per_page", count)]),
    )
    .await?;

    Ok(answer
        .items
        .into_iter()
        .map(|repository| {
            Hit::new(
                repository.full_name,
                repository.html_url,
                repository.description.unwrap_or_default(),
            )
        })
        .collect())
}
