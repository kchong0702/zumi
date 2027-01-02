use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use uuid::Uuid;

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Status {
    Waiting,
    Allowed,
    Auto,
    Always,
    Denied,
    Replaced,
    Expired,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Approval {
    id: String,
    run_id: String,
    thread_id: Uuid,
    status: Status,
    card: Option<Map<String, Value>>,
}
