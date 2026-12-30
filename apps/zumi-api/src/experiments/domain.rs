use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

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
pub(crate) struct ExperimentDetails {
    edited: bool,
}
