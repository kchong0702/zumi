use serde::{Deserialize, Serialize};
use strum::{EnumString, IntoStaticStr};

#[derive(Clone, Copy, Default, Serialize, Deserialize, EnumString, IntoStaticStr)]
#[serde(rename_all = "snake_case")]
#[strum(serialize_all = "snake_case")]
pub(crate) enum ApprovalMode {
    Ask,
    #[default]
    Auto,
    AlwaysApprove,
}

#[derive(Clone, Copy, Default, Serialize, Deserialize, EnumString, IntoStaticStr)]
#[serde(rename_all = "snake_case")]
#[strum(serialize_all = "snake_case")]
pub(crate) enum FollowUp {
    #[default]
    Queue,
    Steer,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Settings {
    pub(crate) approvals: ApprovalMode,
    pub(crate) follow_up: FollowUp,
    pub(crate) capabilities_off: Vec<String>,
    pub(crate) always_allowed_tools: Vec<String>,
    pub(crate) daily_limit: f64,
}
