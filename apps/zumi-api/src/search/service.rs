use std::collections::{BTreeMap, HashSet};

use serde::de::DeserializeOwned;

use crate::config::{self, Provider, RerankApi, Site};

use super::{
    arxiv, brave,
    domain::{Found, Hit, Tried},
    error::Failure,
    exa, github, openalex,
    rerank::Reranker,
    searxng, stack_overflow, tavily, wikipedia,
};

pub(super) async fn checked<T: DeserializeOwned>(
    request: reqwest::RequestBuilder,
) -> Result<T, Failure> {
    let response = request.send().await?;

    if !response.status().is_success() {
        return Err(Failure::Refused(response.status()));
    }

    Ok(response.json().await?)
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
        Site::Openalex => openalex::search(http, url, query, &count).await?,
        Site::Arxiv => arxiv::search(http, url, query, &count).await?,
        Site::Github => github::search(http, url, query, &count).await?,
        Site::Wikipedia => wikipedia::search(http, url, query, &count).await?,
        Site::StackOverflow => stack_overflow::search(http, url, query, &count).await?,
    };

    Ok(hits
        .into_iter()
        .map(|hit| Hit {
            site: Some(site),
            ..hit
        })
        .collect())
}

async fn public_sites(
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

    async fn ranked(
        &self,
        query: &str,
        hits: Vec<Hit>,
        count: u8,
        tried: &mut Vec<Tried>,
    ) -> Vec<Hit> {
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

            let ranked = self
                .reranker
                .ranked(query, &texts)
                .await
                .map_err(reqwest::Error::without_url);

            if matches!(rerank.api, RerankApi::Cohere) {
                tried.push(Tried {
                    provider: "cohere",
                    failed: ranked.is_err(),
                    results: texts.len(),
                });
            }

            match ranked {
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
            Provider::PublicSites => public_sites(http, &config.public_sites, query, count).await,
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
                    let mut tried = Tried::failures(&failures);
                    tried.push(Tried {
                        provider: provider.name(),
                        failed: false,
                        results: hits.len(),
                    });

                    let results = self.ranked(query, hits, count, &mut tried).await;

                    return Ok(Found::new(provider, results, tried));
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
