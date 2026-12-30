use serde::{Deserialize, Serialize};
use time::OffsetDateTime;
use uuid::Uuid;

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ThreadKind {
    General,
    Note,
    Research,
    Background,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Thread {
    id: Uuid,
    kind: ThreadKind,
    subject: Option<String>,
    #[serde(with = "time::serde::rfc3339")]
    created_at: OffsetDateTime,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct NewThread {
    kind: ThreadKind,
    #[serde(skip_serializing_if = "Option::is_none")]
    subject: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Role {
    User,
    Assistant,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Message {
    id: Uuid,
    run_id: String,
    role: Role,
    content: String,
    scheduled: bool,
    #[serde(with = "time::serde::rfc3339")]
    created_at: OffsetDateTime,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum StepStatus {
    Open,
    Answered,
    NotFound,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct ResearchStep {
    question: String,
    status: StepStatus,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ResearchStatus {
    AwaitingApproval,
    Registering,
    Pending,
    Running,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct DeepResearch {
    thread_id: Uuid,
    run_id: Uuid,
    status: ResearchStatus,
    question: String,
    elapsed_s: f64,
    steps: Option<Vec<ResearchStep>>,
    round: Option<u32>,
    max_rounds: Option<u32>,
    note: Option<String>,
    interrupt_id: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum FollowUp {
    Queue,
    Steer,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ApprovalMode {
    Ask,
    Auto,
    AlwaysApprove,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Preferences {
    #[serde(skip_serializing_if = "Option::is_none")]
    follow_up: Option<FollowUp>,
    #[serde(skip_serializing_if = "Option::is_none")]
    approvals: Option<ApprovalMode>,
}
