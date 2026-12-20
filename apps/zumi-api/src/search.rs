mod brave;
mod error;
mod exa;
mod searxng;
mod sites;
mod tavily;

use std::{collections::HashSet, fmt::Write};

use serde::{Serialize, de::DeserializeOwned};

use crate::{
    config::{self, Provider, Site},
    rerank::Reranker,
};

use error::Failure;

/// A web search provider, as `[search] order` names it.
impl Provider {
    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Exa => "exa",
            Self::Tavily => "tavily",
            Self::Brave => "brave",
            Self::Searxng => "searxng",
            Self::PublicSites => "public_sites",
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Exa => "Exa",
            Self::Tavily => "Tavily",
            Self::Brave => "Brave",
            Self::Searxng => {
                "SearXNG, fallback quality: snippets from a metasearch engine, so open a page before you rely on it"
            }
            Self::PublicSites => {
                "public sites: OpenAlex, arXiv, GitHub, Wikipedia and Stack Overflow, each result naming its site"
            }
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Hit {
    title: String,
    url: String,
    text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    site: Option<Site>,
}

impl Hit {
    fn new(title: String, url: String, text: String) -> Self {
        Self {
            title,
            url,
            text,
            site: None,
        }
    }
}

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

    pub(crate) fn listed(&self, query: &str, max_chars: usize) -> String {
        let mut listed = format!(
            "Results for: {query}\nProvider: {}\n",
            self.provider.label()
        );

        for (number, hit) in self.results.iter().enumerate() {
            let text: String = hit.text.chars().take(max_chars).collect();
            let cut = hit.text.chars().count() - text.chars().count();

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

            let _ = writeln!(listed, "Snippet:\n{text}");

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

async fn checked<T: DeserializeOwned>(request: reqwest::RequestBuilder) -> Result<T, Failure> {
    let response = request.send().await?;

    if !response.status().is_success() {
        return Err(Failure::Refused(response.status()));
    }

    Ok(response.json().await?)
}

pub(crate) struct Search {
    http: reqwest::Client,
    pub(crate) config: config::Search,
    reranker: Reranker,
}

impl Search {
    pub(crate) fn new(http: reqwest::Client, config: config::Search, reranker: Reranker) -> Self {
        Self {
            http,
            config,
            reranker,
        }
    }

    async fn ranked(&self, query: &str, hits: Vec<Hit>, count: u8) -> Vec<Hit> {
        let rerank = &self.reranker.config;
        let mut seen = HashSet::new();

        let mut hits: Vec<Hit> = hits
            .into_iter()
            .filter(|hit| seen.insert(hit.url.clone()))
            .collect();

        if !rerank.url.is_empty() && !hits.is_empty() {
            let texts: Vec<String> = hits
                .iter()
                .map(|hit| {
                    let preview: String = hit.text.chars().take(rerank.max_chars).collect();
                    format!("{}\n{preview}", hit.title)
                })
                .collect();

            match self
                .reranker
                .ranked(query, &texts)
                .await
                .map_err(reqwest::Error::without_url)
            {
                Ok(order) => {
                    let mut unranked: Vec<Option<Hit>> = hits.into_iter().map(Some).collect();

                    hits = order
                        .into_iter()
                        .filter_map(|index| unranked.get_mut(index).and_then(Option::take))
                        .collect();
                }
                Err(failure) => {
                    tracing::warn!(
                        ?failure,
                        "the reranker failed, so the provider's order stays"
                    );
                }
            }
        }

        hits.truncate(count.into());

        hits
    }

    async fn ask(&self, provider: Provider, query: &str, count: u8) -> Result<Vec<Hit>, Failure> {
        let http = &self.http;
        let config = &self.config;

        let settings = config
            .providers
            .get(&provider)
            .filter(|settings| !settings.url.is_empty())
            .ok_or(Failure::NoUrl);

        match provider {
            Provider::Exa => {
                exa::search(http, settings?, query, count, config.highlight_chars).await
            }
            Provider::Tavily => tavily::search(http, settings?, query, count).await,
            Provider::Brave => brave::search(http, settings?, query, count).await,
            Provider::Searxng => searxng::search(http, settings?, query, count).await,
            Provider::PublicSites => sites::search(http, &config.public_sites, query, count).await,
        }
    }

    pub(crate) async fn web(
        &self,
        query: &str,
        count: u8,
    ) -> Result<Found, Vec<(Provider, Failure)>> {
        let asked = if self.reranker.config.url.is_empty() {
            count
        } else {
            self.config.rerank_depth
        };

        let mut failures = Vec::new();
        for &provider in &self.config.priority {
            match self.ask(provider, query, asked).await {
                Ok(hits) => {
                    return Ok(Found::new(provider, self.ranked(query, hits, count).await));
                }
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
