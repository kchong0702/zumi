use percent_encoding::{AsciiSet, CONTROLS, utf8_percent_encode};
use serde::Deserialize;

use super::{domain::Hit, error::Failure, service::checked};

const PAGE_KEY: &AsciiSet = &CONTROLS
    .add(b' ')
    .add(b'"')
    .add(b'#')
    .add(b'%')
    .add(b'<')
    .add(b'>')
    .add(b'?')
    .add(b'\\')
    .add(b'`')
    .add(b'{')
    .add(b'}');

#[derive(Deserialize)]
struct WikipediaPage {
    key: String,
    title: String,
    description: Option<String>,
}

#[derive(Deserialize)]
struct WikipediaAnswer {
    pages: Vec<WikipediaPage>,
}

pub(super) async fn search(
    http: &reqwest::Client,
    url: &str,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: WikipediaAnswer = checked(
        http.get(format!("{url}/w/rest.php/v1/search/page"))
            .query(&[("q", query), ("limit", count)]),
    )
    .await?;

    Ok(answer
        .pages
        .into_iter()
        .map(|page| {
            Hit::new(
                page.title,
                format!("{url}/wiki/{}", utf8_percent_encode(&page.key, PAGE_KEY)),
                page.description.unwrap_or_default(),
            )
        })
        .collect())
}
