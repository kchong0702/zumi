mod error;

use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;

use crate::domain::AgentRunStatus;

pub(crate) use error::{MalformedEvent, NegativeEventId};

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(try_from = "i64")]
pub(crate) struct EventId(i64);

impl TryFrom<i64> for EventId {
    type Error = NegativeEventId;

    fn try_from(id: i64) -> Result<Self, Self::Error> {
        if id < 0 {
            Err(NegativeEventId)
        } else {
            Ok(Self(id))
        }
    }
}

impl From<EventId> for i64 {
    fn from(id: EventId) -> Self {
        id.0
    }
}

pub(crate) struct HarnessEvent {
    pub(crate) id: Option<EventId>,
    pub(crate) end: Option<AgentRunStatus>,
    pub(crate) data: Box<RawValue>,
}

#[derive(Deserialize)]
struct Outcome {
    #[serde(rename = "type", default)]
    kind: String,
}

#[derive(Deserialize)]
struct Head {
    #[serde(rename = "type", default)]
    kind: String,
    outcome: Option<Outcome>,
}

pub(crate) fn parse(
    id: Option<String>,
    data: String,
    max_event_bytes: usize,
) -> Result<HarnessEvent, MalformedEvent> {
    if data.len() > max_event_bytes {
        return Err(MalformedEvent("an event is larger than max_event_bytes"));
    }

    let id = id
        .map(|id| {
            id.parse::<i64>()
                .ok()
                .and_then(|id| EventId::try_from(id).ok())
                .ok_or(MalformedEvent("an event id is not a number"))
        })
        .transpose()?;

    let head: Head =
        serde_json::from_str(&data).map_err(|_| MalformedEvent("an event is not JSON"))?;

    let end = match head.kind.as_str() {
        "RUN_FINISHED"
            if head
                .outcome
                .is_some_and(|outcome| outcome.kind == "cancelled") =>
        {
            Some(AgentRunStatus::Cancelled)
        }
        "RUN_FINISHED" => Some(AgentRunStatus::Finished),
        "RUN_ERROR" => Some(AgentRunStatus::Error),
        _ => None,
    };

    let data = RawValue::from_string(data).map_err(|_| MalformedEvent("an event is not JSON"))?;

    Ok(HarnessEvent { id, end, data })
}
