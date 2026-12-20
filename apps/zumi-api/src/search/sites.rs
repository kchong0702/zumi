use std::collections::{BTreeMap, HashMap};

use atom_syndication::Feed;
use percent_encoding::{AsciiSet, CONTROLS, utf8_percent_encode};
use reqwest::header::ACCEPT;
use serde::Deserialize;

use super::{Hit, checked, error::Failure};
use crate::config::Site;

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

/// Where each keyless public site is.
impl Site {
    const ALL: [Self; 5] = [
        Self::Openalex,
        Self::Arxiv,
        Self::Github,
        Self::Wikipedia,
        Self::StackOverflow,
    ];

    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Openalex => "openalex",
            Self::Arxiv => "arxiv",
            Self::Github => "github",
            Self::Wikipedia => "wikipedia",
            Self::StackOverflow => "stack_overflow",
        }
    }
}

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

async fn openalex(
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

async fn arxiv(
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

async fn github(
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

async fn wikipedia(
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

async fn stack_overflow(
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

async fn site(
    http: &reqwest::Client,
    urls: &BTreeMap<Site, String>,
    site: Site,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    let url = urls.get(&site).ok_or(Failure::NoUrl)?;
    let count = count.to_string();

    let hits = match site {
        Site::Openalex => openalex(http, url, query, &count).await?,
        Site::Arxiv => arxiv(http, url, query, &count).await?,
        Site::Github => github(http, url, query, &count).await?,
        Site::Wikipedia => wikipedia(http, url, query, &count).await?,
        Site::StackOverflow => stack_overflow(http, url, query, &count).await?,
    };

    Ok(hits
        .into_iter()
        .map(|hit| Hit {
            site: Some(site),
            ..hit
        })
        .collect())
}

pub(super) async fn search(
    http: &reqwest::Client,
    urls: &BTreeMap<Site, String>,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    let (openalex, arxiv, github, wikipedia, stack_overflow) = tokio::join!(
        site(http, urls, Site::Openalex, query, count),
        site(http, urls, Site::Arxiv, query, count),
        site(http, urls, Site::Github, query, count),
        site(http, urls, Site::Wikipedia, query, count),
        site(http, urls, Site::StackOverflow, query, count),
    );

    let mut lists = Vec::new();
    let mut failures = Vec::new();
    for (site, answer) in
        Site::ALL
            .into_iter()
            .zip([openalex, arxiv, github, wikipedia, stack_overflow])
    {
        match answer {
            Ok(hits) => lists.push(hits.into_iter()),
            Err(failure) => failures.push((site, failure)),
        }
    }

    if lists.is_empty() {
        return Err(Failure::Sites(failures));
    }

    let mut merged = Vec::new();
    loop {
        let before = merged.len();
        merged.extend(lists.iter_mut().filter_map(Iterator::next));

        if merged.len() == before {
            break;
        }
    }

    merged.truncate(count.into());

    Ok(merged)
}
