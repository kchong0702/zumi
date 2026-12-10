mod error;

use std::{collections::HashMap, fmt::Write};

use atom_syndication::Feed;
use percent_encoding::{AsciiSet, CONTROLS, utf8_percent_encode};
use reqwest::header::ACCEPT;
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::json;

use crate::config;

use error::Failure;

/// The characters a Wikipedia page key must not hold raw in a URL path.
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

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Provider {
    Exa,
    Brave,
    Searxng,
    SiteApis,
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

impl Provider {
    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Exa => "exa",
            Self::Brave => "brave",
            Self::Searxng => "searxng",
            Self::SiteApis => "site_apis",
        }
    }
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

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Hit {
    title: String,
    url: String,
    text: String,
    is_snippet: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    site: Option<Site>,
}

impl Hit {
    fn snippet(title: String, url: String, text: String) -> Self {
        Self {
            title,
            url,
            text,
            is_snippet: true,
            site: None,
        }
    }
}

/// The results of the first provider that answered.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Found {
    pub(crate) provider: Provider,
    fallback_quality: bool,
    results: Vec<Hit>,
}

impl Found {
    fn new(provider: Provider, results: Vec<Hit>) -> Self {
        Self {
            provider,
            fallback_quality: matches!(provider, Provider::Searxng),
            results,
        }
    }

    /// The results as numbered text for a model, each text cut to `max_chars`.
    pub(crate) fn listed(&self, query: &str, max_chars: usize) -> String {
        let provider = match self.provider {
            Provider::Exa => "Exa",
            Provider::Brave => "Brave",
            Provider::Searxng => {
                "SearXNG, fallback quality: snippets from a metasearch engine, so open a page before you rely on it"
            }
            Provider::SiteApis => {
                "site APIs: OpenAlex, arXiv, GitHub, Wikipedia and Stack Overflow, each result naming its site"
            }
        };
        let mut listed = format!("Results for: {query}\nProvider: {provider}\n");
        for (number, hit) in self.results.iter().enumerate() {
            let text: String = hit.text.chars().take(max_chars).collect();
            let cut = hit.text.chars().count() - text.chars().count();
            let label = if hit.is_snippet {
                "Snippet"
            } else {
                "Page text"
            };
            let _ = write!(
                listed,
                "\n{}. {}\nURL: {}\n",
                number + 1,
                hit.title,
                hit.url
            );
            if let Some(site) = hit.site {
                let _ = writeln!(listed, "Site: {}", site.name());
            }
            let _ = writeln!(listed, "{label}:\n{text}");
            if cut > 0 {
                let _ = writeln!(listed, "[cut: {cut} more characters]");
            }
        }
        if self.results.is_empty() {
            listed.push_str("\nNo results.\n");
        }
        listed
    }
}

#[derive(Deserialize)]
struct ExaAnswer {
    results: Vec<ExaResult>,
}

#[derive(Deserialize)]
struct ExaResult {
    title: Option<String>,
    url: String,
    text: Option<String>,
}

#[derive(Deserialize)]
struct BraveAnswer {
    web: Option<BraveWeb>,
}

#[derive(Deserialize)]
struct BraveWeb {
    results: Vec<BraveResult>,
}

#[derive(Deserialize)]
struct BraveResult {
    title: String,
    url: String,
    #[serde(default)]
    description: String,
}

#[derive(Deserialize)]
struct SearxngAnswer {
    results: Vec<SearxngResult>,
}

#[derive(Deserialize)]
struct SearxngResult {
    title: String,
    url: String,
    #[serde(default)]
    content: String,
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

async fn checked<T: DeserializeOwned>(request: reqwest::RequestBuilder) -> Result<T, Failure> {
    let response = request.send().await?;
    if !response.status().is_success() {
        return Err(Failure::Refused(response.status()));
    }
    Ok(response.json().await?)
}

/// Web search through Exa, Brave, `SearXNG` and then the site APIs, each asked only when the one
/// before fails.
pub(crate) struct Search {
    http: reqwest::Client,
    pub(crate) config: config::Search,
}

impl Search {
    pub(crate) fn new(http: reqwest::Client, config: config::Search) -> Self {
        Self { http, config }
    }

    async fn exa(&self, query: &str, count: u8) -> Result<Vec<Hit>, Failure> {
        if self.config.exa_api_key.is_empty() {
            return Err(Failure::NoKey);
        }
        let answer: ExaAnswer = checked(
            self.http
                .post(format!("{}/search", self.config.exa_url))
                .header("x-api-key", &self.config.exa_api_key)
                .json(&json!({
                    "query": query,
                    "type": "auto",
                    "numResults": count,
                    "contents": { "text": { "maxCharacters": self.config.max_text_chars } },
                })),
        )
        .await?;
        Ok(answer
            .results
            .into_iter()
            .map(|result| Hit {
                title: result.title.unwrap_or_else(|| result.url.clone()),
                is_snippet: result.text.is_none(),
                text: result.text.unwrap_or_default(),
                url: result.url,
                site: None,
            })
            .collect())
    }

    async fn brave(&self, query: &str, count: u8) -> Result<Vec<Hit>, Failure> {
        if self.config.brave_api_key.is_empty() {
            return Err(Failure::NoKey);
        }
        let answer: BraveAnswer = checked(
            self.http
                .get(format!("{}/res/v1/web/search", self.config.brave_url))
                .header("X-Subscription-Token", &self.config.brave_api_key)
                .header(ACCEPT, "application/json")
                .query(&[("q", query), ("count", &count.to_string())]),
        )
        .await?;
        Ok(answer
            .web
            .map_or_default(|web| web.results)
            .into_iter()
            .map(|result| Hit::snippet(result.title, result.url, result.description))
            .collect())
    }

    async fn searxng(&self, query: &str, count: u8) -> Result<Vec<Hit>, Failure> {
        if self.config.searxng_url.is_empty() {
            return Err(Failure::NoUrl);
        }
        let answer: SearxngAnswer = checked(
            self.http
                .get(format!("{}/search", self.config.searxng_url))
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
            .map(|result| Hit::snippet(result.title, result.url, result.content))
            .collect())
    }

    async fn openalex(&self, query: &str, count: &str) -> Result<Vec<Hit>, Failure> {
        let answer: OpenalexAnswer = checked(
            self.http
                .get(format!("{}/works", self.config.openalex_url))
                .query(&[("search", query), ("per_page", count)]),
        )
        .await?;
        Ok(answer
            .results
            .into_iter()
            .map(|work| {
                Hit::snippet(
                    work.display_name.unwrap_or_else(|| work.id.clone()),
                    work.doi.unwrap_or(work.id),
                    work.abstract_inverted_index
                        .as_ref()
                        .map_or_default(abstract_text),
                )
            })
            .collect())
    }

    async fn arxiv(&self, query: &str, count: &str) -> Result<Vec<Hit>, Failure> {
        let response = self
            .http
            .get(format!("{}/api/query", self.config.arxiv_url))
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
                Hit::snippet(
                    entry.title().value.trim().to_owned(),
                    entry.id().to_owned(),
                    entry
                        .summary()
                        .map_or_default(|summary| summary.value.trim().to_owned()),
                )
            })
            .collect())
    }

    async fn github(&self, query: &str, count: &str) -> Result<Vec<Hit>, Failure> {
        let answer: GithubAnswer = checked(
            self.http
                .get(format!("{}/search/repositories", self.config.github_url))
                .header(ACCEPT, "application/vnd.github+json")
                .query(&[("q", query), ("per_page", count)]),
        )
        .await?;
        Ok(answer
            .items
            .into_iter()
            .map(|repository| {
                Hit::snippet(
                    repository.full_name,
                    repository.html_url,
                    repository.description.unwrap_or_default(),
                )
            })
            .collect())
    }

    async fn wikipedia(&self, query: &str, count: &str) -> Result<Vec<Hit>, Failure> {
        let answer: WikipediaAnswer = checked(
            self.http
                .get(format!(
                    "{}/w/rest.php/v1/search/page",
                    self.config.wikipedia_url
                ))
                .query(&[("q", query), ("limit", count)]),
        )
        .await?;
        Ok(answer
            .pages
            .into_iter()
            .map(|page| {
                Hit::snippet(
                    page.title,
                    format!(
                        "{}/wiki/{}",
                        self.config.wikipedia_url,
                        utf8_percent_encode(&page.key, PAGE_KEY)
                    ),
                    page.description.unwrap_or_default(),
                )
            })
            .collect())
    }

    async fn stack_overflow(&self, query: &str, count: &str) -> Result<Vec<Hit>, Failure> {
        let answer: StackExchangeAnswer = checked(
            self.http
                .get(format!(
                    "{}/2.3/search/advanced",
                    self.config.stack_exchange_url
                ))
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
                Hit::snippet(
                    question.title,
                    question.link,
                    format!("{} votes, {answered}", question.score),
                )
            })
            .collect())
    }

    async fn site(&self, site: Site, query: &str, count: u8) -> Result<Vec<Hit>, Failure> {
        let count = count.to_string();
        let hits = match site {
            Site::Openalex => self.openalex(query, &count).await?,
            Site::Arxiv => self.arxiv(query, &count).await?,
            Site::Github => self.github(query, &count).await?,
            Site::Wikipedia => self.wikipedia(query, &count).await?,
            Site::StackOverflow => self.stack_overflow(query, &count).await?,
        };
        Ok(hits
            .into_iter()
            .map(|hit| Hit {
                site: Some(site),
                ..hit
            })
            .collect())
    }

    async fn sites(&self, query: &str, count: u8) -> Result<Vec<Hit>, Failure> {
        let (openalex, arxiv, github, wikipedia, stack_overflow) = tokio::join!(
            self.site(Site::Openalex, query, count),
            self.site(Site::Arxiv, query, count),
            self.site(Site::Github, query, count),
            self.site(Site::Wikipedia, query, count),
            self.site(Site::StackOverflow, query, count),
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

    /// Up to `count` results from the first provider that answers, or each provider's failure.
    pub(crate) async fn web(
        &self,
        query: &str,
        count: u8,
    ) -> Result<Found, Vec<(Provider, Failure)>> {
        let mut failures = Vec::new();
        for provider in [
            Provider::Exa,
            Provider::Brave,
            Provider::Searxng,
            Provider::SiteApis,
        ] {
            let answer = match provider {
                Provider::Exa => self.exa(query, count).await,
                Provider::Brave => self.brave(query, count).await,
                Provider::Searxng => self.searxng(query, count).await,
                Provider::SiteApis => self.sites(query, count).await,
            };
            match answer {
                Ok(hits) => return Ok(Found::new(provider, hits)),
                Err(failure) => {
                    tracing::warn!(
                        provider = provider.name(),
                        ?failure,
                        "a search provider failed"
                    );
                    failures.push((provider, failure));
                }
            }
        }
        Err(failures)
    }
}
