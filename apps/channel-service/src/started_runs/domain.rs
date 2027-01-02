use serde::Deserialize;
use time::OffsetDateTime;
use uuid::Uuid;

use crate::domain::AgentRunId;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct RunStarted {
    pub(super) run_id: AgentRunId,
    pub(super) user_id: Uuid,
}

pub(super) struct StartedRun {
    pub(super) id: AgentRunId,
    pub(super) user_id: Uuid,
    pub(super) expires_at: OffsetDateTime,
}

#[cfg(test)]
mod tests {
    use serde_json::{Map, Value};

    use super::RunStarted;

    #[test]
    fn reads_what_the_schema_requires() {
        let schema: Value = serde_json::from_str(include_str!(
            "../../../../lib/nats/runs.started.schema.json"
        ))
        .unwrap();

        let message: Map<String, Value> = schema["required"]
            .as_array()
            .unwrap()
            .iter()
            .zip(1_u128..)
            .map(|(name, id)| {
                let id = uuid::Uuid::from_u128(id).to_string();
                (name.as_str().unwrap().to_owned(), id.into())
            })
            .collect();

        let started: RunStarted = serde_json::from_value(message.clone().into()).unwrap();

        assert_eq!(message["runId"], started.run_id.to_string());
        assert_eq!(message["userId"], started.user_id.to_string());
    }
}
