use std::time::Duration;

use serde::Deserialize;
use serde_json::json;

use super::{checked, error::Failure};

/// The API a reranker answers at `{url}/rerank`.
#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RerankApi {
    /// Hugging Face text-embeddings-inference, self-hosted.
    Tei,
    /// Cohere's rerank API, which Novita, Jina, `SiliconFlow` and vLLM also serve.
    Cohere,
}

/// The reranker, the API it answers and how much it reads.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rerank {
    /// Reranking is off while this is empty.
    #[serde(default)]
    pub url: String,
    pub api: RerankApi,
    /// The model a `cohere` API runs, such as `baai/bge-reranker-v2-m3`.
    #[serde(default)]
    pub model: String,
    /// Sent as a bearer token when set.
    #[serde(default)]
    pub api_key: String,
    /// Results asked of the provider while reranking is on.
    pub depth: u8,
    /// Most characters of each result's preview the reranker reads, after its title.
    pub max_chars: usize,
    /// Bounds the call to the reranker, from connecting to the last byte.
    #[serde(with = "humantime_serde")]
    pub timeout: Duration,
}

#[derive(Deserialize)]
struct TeiRank {
    index: usize,
    score: f32,
}

#[derive(Deserialize)]
struct CohereRanks {
    results: Vec<CohereRank>,
}

#[derive(Deserialize)]
struct CohereRank {
    index: usize,
    relevance_score: f32,
}

pub(super) async fn ranked(
    http: &reqwest::Client,
    config: &Rerank,
    query: &str,
    texts: &[String],
) -> Result<Vec<usize>, Failure> {
    let mut request = http
        .post(format!("{}/rerank", config.url))
        .timeout(config.timeout);
    if !config.api_key.is_empty() {
        request = request.bearer_auth(&config.api_key);
    }
    let mut ranks: Vec<(usize, f32)> = match config.api {
        RerankApi::Tei => {
            let ranks: Vec<TeiRank> =
                checked(request.json(&json!({ "query": query, "texts": texts, "truncate": true })))
                    .await?;
            ranks
                .into_iter()
                .map(|rank| (rank.index, rank.score))
                .collect()
        }
        RerankApi::Cohere => {
            let ranks: CohereRanks = checked(
                request.json(&json!({ "model": config.model, "query": query, "documents": texts })),
            )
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
