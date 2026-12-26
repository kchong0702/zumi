use reqwest::RequestBuilder;
use secrecy::ExposeSecret;
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::json;

use crate::config::{Rerank, RerankApi};

#[derive(Deserialize)]
struct TeiRank {
    index: usize,
    score: f32,
}

#[derive(Deserialize)]
struct CohereRank {
    index: usize,
    relevance_score: f32,
}

#[derive(Deserialize)]
struct CohereRanks {
    results: Vec<CohereRank>,
}

async fn answer<T: DeserializeOwned>(request: RequestBuilder) -> reqwest::Result<T> {
    let response = request.send().await?.error_for_status()?;

    response.json().await
}

pub(crate) struct Reranker {
    http: reqwest::Client,
    pub(crate) config: Rerank,
}

impl Reranker {
    pub(crate) fn new(http: reqwest::Client, config: Rerank) -> Self {
        Self { http, config }
    }

    pub(crate) async fn ranked(
        &self,
        query: &str,
        texts: &[String],
    ) -> reqwest::Result<Vec<usize>> {
        let config = &self.config;

        let mut request = self
            .http
            .post(format!("{}/rerank", config.url))
            .timeout(config.timeout);

        if !config.api_key.expose_secret().is_empty() {
            request = request.bearer_auth(config.api_key.expose_secret());
        }

        let mut ranks: Vec<(usize, f32)> = match config.api {
            RerankApi::Tei => {
                let ranks: Vec<TeiRank> = answer(
                    request.json(&json!({ "query": query, "texts": texts, "truncate": true })),
                )
                .await?;

                ranks
                    .into_iter()
                    .map(|rank| (rank.index, rank.score))
                    .collect()
            }
            RerankApi::Cohere => {
                let ranks: CohereRanks =
                    answer(request.json(
                        &json!({ "model": config.model, "query": query, "documents": texts }),
                    ))
                    .await?;

                ranks
                    .results
                    .into_iter()
                    .map(|rank| (rank.index, rank.relevance_score))
                    .collect()
            }
        };

        ranks.sort_by(|a, b| b.1.total_cmp(&a.1));

        Ok(ranks.into_iter().map(|(index, _)| index).collect())
    }
}
