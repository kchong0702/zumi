use uuid::Uuid;

use crate::domain::{EventId, Input};

pub(crate) enum Begin {
    Post { thread_id: Uuid, input: Input },
    After(EventId),
}
