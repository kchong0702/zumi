use serde::Deserialize;

use super::{domain::Hit, error::Failure, service::checked};

#[derive(Deserialize)]
struct StackExchangeQuestion {
    title: String,
    link: String,
    score: i64,
    is_answered: bool,
}

#[derive(Deserialize)]
struct StackExchangeAnswer {
    items: Vec<StackExchangeQuestion>,
}

pub(super) async fn search(
    http: &reqwest::Client,
    url: &str,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: StackExchangeAnswer =
        checked(http.get(format!("{url}/2.3/search/advanced")).query(&[
            ("q", query),
            ("site", "stackoverflow"),
            ("order", "desc"),
            ("sort", "relevance"),
            ("pagesize", count),
        ]))
        .await?;

    Ok(answer
        .items
        .into_iter()
        .map(|question| {
            let answered = if question.is_answered {
                "answered"
            } else {
                "not answered"
            };

            Hit::new(
                question.title,
                question.link,
                format!("{} votes, {answered}", question.score),
            )
        })
        .collect())
}
