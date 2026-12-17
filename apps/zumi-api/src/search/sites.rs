use std::collections::HashMap;

use atom_syndication::Feed;
use percent_encoding::{AsciiSet, CONTROLS, utf8_percent_encode};
use reqwest::header::ACCEPT;
use serde::{Deserialize, Serialize};

use super::{Hit, checked, error::Failure};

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

/// Where each keyless site API is.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SiteApis {
    pub openalex_url: String,
    pub arxiv_url: String,
    pub github_url: String,
    pub wikipedia_url: String,
    pub stack_exchange_url: String,
}

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Site {
    Openalex,
    Arxiv,
    Github,
    Wikipedia,
    StackOverflow,
}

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
struct OpenalexAnswer {
    results: Vec<OpenalexWork>,
}

#[derive(Deserialize)]
struct OpenalexWork {
    id: String,
    doi: Option<String>,
    display_name: Option<String>,
    abstract_inverted_index: Option<HashMap<String, Vec<usize>>>,
}

#[derive(Deserialize)]
struct GithubAnswer {
    items: Vec<GithubRepository>,
}

#[derive(Deserialize)]
struct GithubRepository {
    full_name: String,
    html_url: String,
    description: Option<String>,
}

#[derive(Deserialize)]
struct WikipediaAnswer {
    pages: Vec<WikipediaPage>,
}

#[derive(Deserialize)]
struct WikipediaPage {
    key: String,
    title: String,
    description: Option<String>,
}

#[derive(Deserialize)]
struct StackExchangeAnswer {
    items: Vec<StackExchangeQuestion>,
}

#[derive(Deserialize)]
struct StackExchangeQuestion {
    title: String,
    link: String,
    score: i64,
    is_answered: bool,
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
    config: &SiteApis,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: OpenalexAnswer = checked(
        http.get(format!("{}/works", config.openalex_url))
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
    config: &SiteApis,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let response = http
        .get(format!("{}/api/query", config.arxiv_url))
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
    config: &SiteApis,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: GithubAnswer = checked(
        http.get(format!("{}/search/repositories", config.github_url))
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
    config: &SiteApis,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: WikipediaAnswer = checked(
        http.get(format!(
            "{}/w/rest.php/v1/search/page",
            config.wikipedia_url
        ))
        .query(&[("q", query), ("limit", count)]),
    )
    .await?;
    Ok(answer
        .pages
        .into_iter()
        .map(|page| {
            Hit::new(
                page.title,
                format!(
                    "{}/wiki/{}",
                    config.wikipedia_url,
                    utf8_percent_encode(&page.key, PAGE_KEY)
                ),
                page.description.unwrap_or_default(),
            )
        })
        .collect())
}

async fn stack_overflow(
    http: &reqwest::Client,
    config: &SiteApis,
    query: &str,
    count: &str,
) -> Result<Vec<Hit>, Failure> {
    let answer: StackExchangeAnswer = checked(
        http.get(format!("{}/2.3/search/advanced", config.stack_exchange_url))
            .query(&[
                ("q", query),
                ("site", "stackoverflow"),
                ("order", "desc"),
                ("sort", "relevance"),
                ("pagesize", count),
            ]),
    )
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
    config: &SiteApis,
    site: Site,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    let count = count.to_string();
    let hits = match site {
        Site::Openalex => openalex(http, config, query, &count).await?,
        Site::Arxiv => arxiv(http, config, query, &count).await?,
        Site::Github => github(http, config, query, &count).await?,
        Site::Wikipedia => wikipedia(http, config, query, &count).await?,
        Site::StackOverflow => stack_overflow(http, config, query, &count).await?,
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
    config: &SiteApis,
    query: &str,
    count: u8,
) -> Result<Vec<Hit>, Failure> {
    let (openalex, arxiv, github, wikipedia, stack_overflow) = tokio::join!(
        site(http, config, Site::Openalex, query, count),
        site(http, config, Site::Arxiv, query, count),
        site(http, config, Site::Github, query, count),
        site(http, config, Site::Wikipedia, query, count),
        site(http, config, Site::StackOverflow, query, count),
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
