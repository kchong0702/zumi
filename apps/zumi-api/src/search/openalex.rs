use std::collections::HashMap;

use serde::Deserialize;

use super::{domain::Hit, error::Failure, service::checked};

#[derive(Deserialize)]
struct OpenalexWork {
    id: String,
    doi: Option<String>,
    display_name: Option<String>,
    abstract_inverted_index: Option<HashMap<String, Vec<usize>>>,
}

#[derive(Deserialize)]
struct OpenalexAnswer {
    results: Vec<OpenalexWork>,
}

fn abstract_text(index: &HashMap<String, Vec<usize>>) -> String {
    let mut words: Vec<(usize, &str)> = index
        .iter()
        .flat_map(|(word, positions)| positions.iter().map(move |at| (*at, word.as_str())))
        .collect();

    words.sort_unstable();

    words
        .into_iter()
        .map(|(_, word)| word)
        .collect::<Vec<_>>()
        .join(" ")
}

pub(super) async fn search(
    http: &reqwest::Client,
    url: &str,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: OpenalexAnswer = checked(
        http.get(format!("{url}/works"))
            .query(&[("search", query), ("per_page", count)]),
    )
    .await?;

    Ok(answer
        .results
        .into_iter()
        .map(|work| {
            Hit::new(
                work.display_name.unwrap_or_else(|| work.id.clone()),
                work.doi.unwrap_or(work.id),
                work.abstract_inverted_index
                    .as_ref()
                    .map_or_default(abstract_text),
            )
        })
        .collect())
}
