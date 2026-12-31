use jiff::civil::Date;
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;
use uuid::Uuid;

use crate::domain::ThreadKind;

#[derive(Serialize, Deserialize)]
pub(crate) struct DayUsage {
    day: Date,
    runs: u64,
    cost: f64,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct ModelCost {
    agent: String,
    model: Option<String>,
    tokens: u64,
    cost: f64,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct ToolCost {
    tool: String,
    provider: Option<String>,
    calls: u64,
    failures: u64,
    cost: Option<f64>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RunCost {
    run_id: String,
    thread_id: Uuid,
    kind: ThreadKind,
    question: Option<String>,
    #[serde(with = "time::serde::rfc3339")]
    finished_at: OffsetDateTime,
    tokens: u64,
    cost: f64,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct UsageSummary {
    days: Vec<DayUsage>,
    models: Vec<ModelCost>,
    tools: Vec<ToolCost>,
    top_runs: Vec<RunCost>,
    #[serde(default)]
    pub(crate) default_daily_limit: f64,
    currency: String,
}
