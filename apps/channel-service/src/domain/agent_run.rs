mod error;

use std::fmt;

use serde::{Deserialize, Serialize};
use strum::{EnumString, IntoStaticStr};
use uuid::Uuid;

use crate::domain::EventId;

pub(crate) use error::InvalidTransition;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct AgentRunId(Uuid);

impl From<AgentRunId> for Uuid {
    fn from(id: AgentRunId) -> Self {
        id.0
    }
}

impl fmt::Display for AgentRunId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, EnumString, IntoStaticStr)]
#[strum(serialize_all = "lowercase")]
pub enum AgentRunSource {
    App,
    Whatsapp,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, EnumString, IntoStaticStr)]
#[strum(serialize_all = "lowercase")]
pub enum AgentRunStatus {
    Running,
    Finished,
    Cancelled,
    Error,
}

#[derive(Debug, Clone)]
pub struct AgentRun {
    pub id: AgentRunId,
    pub user_id: Uuid,
    pub source: AgentRunSource,
    pub status: AgentRunStatus,
    pub owner: Option<Uuid>,
    pub(crate) last_event_id: EventId,
}

impl AgentRun {
    pub(crate) fn lease(&mut self, owner: Uuid) {
        self.owner = Some(owner);
    }

    pub(crate) fn record_progress(&mut self, event_id: EventId) {
        self.last_event_id = self.last_event_id.max(event_id);
    }

    pub(crate) fn finish(
        &mut self,
        status: AgentRunStatus,
        event_id: EventId,
    ) -> Result<(), InvalidTransition> {
        if self.status != AgentRunStatus::Running || status == AgentRunStatus::Running {
            return Err(InvalidTransition);
        }

        self.status = status;
        self.record_progress(event_id);

        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(status: AgentRunStatus) -> AgentRun {
        AgentRun {
            id: AgentRunId(Uuid::new_v4()),
            user_id: Uuid::new_v4(),
            source: AgentRunSource::App,
            status,
            owner: None,
            last_event_id: EventId::default(),
        }
    }

    #[test]
    fn only_a_running_run_finishes_and_only_into_a_terminal_status() {
        let event_id = EventId::try_from(7).unwrap();

        for status in [
            AgentRunStatus::Finished,
            AgentRunStatus::Cancelled,
            AgentRunStatus::Error,
        ] {
            let mut running = run(AgentRunStatus::Running);
            running.finish(status, event_id).unwrap();

            assert_eq!((running.status, running.last_event_id), (status, event_id));

            assert!(run(status).finish(AgentRunStatus::Error, event_id).is_err());
        }

        assert!(
            run(AgentRunStatus::Running)
                .finish(AgentRunStatus::Running, event_id)
                .is_err()
        );
    }
}
