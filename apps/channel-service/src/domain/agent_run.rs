use std::fmt;

use serde::{Deserialize, Serialize};
use sqlx::FromRow;
use uuid::Uuid;

/// A run's id: the app's message id, which is also the harness's `runId`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, sqlx::Type)]
#[serde(transparent)]
#[sqlx(transparent)]
pub struct AgentRunId(Uuid);

impl fmt::Display for AgentRunId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

/// Where a run came from: the app, a chat channel, or a schedule.
#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum AgentRunSource {
    App,
    Channel,
    Schedule,
}

/// Where a run is in its life.
#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(type_name = "text", rename_all = "lowercase")]
pub enum AgentRunStatus {
    Running,
    Finished,
    Cancelled,
    Error,
}

/// A run the service relays, as `agent_runs` records it.
#[derive(Debug, Clone, FromRow)]
pub struct AgentRun {
    pub id: AgentRunId,
    pub user_id: Uuid,
    pub source: AgentRunSource,
    pub status: AgentRunStatus,
}
