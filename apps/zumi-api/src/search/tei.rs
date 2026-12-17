use std::time::Duration;

use serde::Deserialize;
use serde_json::json;

use super::{checked, error::Failure};

/// The reranker, a Hugging Face text-embeddings-inference server, and how much it reads.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rerank {
    /// Reranking is off while this is empty.
    #[serde(default)]
    pub url: String,
    /// Results asked of the provider while reranking is on.
    pub depth: u8,
    /// Most characters of each result's preview the reranker reads, after its title.
    pub max_chars: usize,
    /// Bounds the call to the reranker, from connecting to the last byte.
    #[serde(with = "humantime_serde")]
    pub timeout: Duration,
}

#[derive(Deserialize)]
struct Rank {
    index: usize,
    score: f32,
}

pub(super) async fn ranked(
    http: &reqwest::Client,
    config: &Rerank,
    query: &str,
    texts: &[String],
) -> Result<Vec<usize>, Failure> {
    let mut ranks: Vec<Rank> = checked(
        http.post(format!("{}/rerank", config.url))
            .timeout(config.timeout)
            .json(&json!({ "query": query, "texts": texts, "truncate": true })),
    )
    .await?;
    ranks.sort_by(|a, b| b.score.total_cmp(&a.score));
    Ok(ranks.into_iter().map(|rank| rank.index).collect())
}
