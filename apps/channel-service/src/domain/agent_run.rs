use std::fmt;

use serde::{Deserialize, Serialize};
use sqlx::FromRow;
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, sqlx::Type)]
#[serde(transparent)]
#[sqlx(transparent)]
pub struct AgentRunId(Uuid);

impl fmt::Display for AgentRunId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum AgentRunSource {
    App,
    Channel,
    Schedule,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum AgentRunStatus {
    Running,
    Finished,
    Cancelled,
    Error,
}

#[derive(Debug, Clone, FromRow)]
pub struct AgentRun {
    pub id: AgentRunId,
    pub user_id: Uuid,
    pub source: AgentRunSource,
    pub status: AgentRunStatus,
}
