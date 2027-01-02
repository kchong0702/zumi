use atom_syndication::Feed;

use super::{domain::Hit, error::Failure};

pub(super) async fn search(
    http: &reqwest::Client,
    url: &str,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let response = http
        .get(format!("{url}/api/query"))
        .query(&[
            ("search_query", format!("all:{query}").as_str()),
            ("max_results", count),
        ])
        .send()
        .await?;

    if !response.status().is_success() {
        return Err(Failure::Refused(response.status()));
    }

    Ok(Feed::read_from(&response.bytes().await?[..])?
        .entries()
        .iter()
        .map(|entry| {
            Hit::new(
                entry.title().value.trim().to_owned(),
                entry.id().to_owned(),
                entry
                    .summary()
                    .map_or_default(|summary| summary.value.trim().to_owned()),
            )
        })
        .collect())
}
