use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use time::OffsetDateTime;

#[derive(Serialize, Deserialize)]
pub(crate) enum Operator {
    #[serde(rename = ">")]
    Above,
    #[serde(rename = ">=")]
    AtLeast,
    #[serde(rename = "<")]
    Below,
    #[serde(rename = "<=")]
    AtMost,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Prediction {
    metric: String,
    operator: Operator,
    threshold: String,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Verdict {
    Supported,
    Refuted,
    Failed,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Experiment {
    run_id: String,
    name: String,
    claim: String,
    prediction: Prediction,
    run: Option<String>,
    verdict: Option<Verdict>,
    result: BTreeMap<String, String>,
    duration_ms: Option<u64>,
    code_path: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Author {
    Agent,
    User,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ExperimentRun {
    run: String,
    claim: String,
    verdict: Verdict,
    result: BTreeMap<String, String>,
    started_by: Author,
    #[serde(with = "time::serde::rfc3339")]
    started_at: OffsetDateTime,
    duration_ms: u64,
    exit_code: i32,
    changed_files: Vec<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ExperimentDetails {
    runs: Vec<ExperimentRun>,
    script_path: String,
    output: String,
    edited: bool,
    edited_files: Vec<String>,
}
