use crate::domain::{EventId, UserMessage};

pub(crate) enum Begin {
    Post(UserMessage),
    After(EventId),
}
