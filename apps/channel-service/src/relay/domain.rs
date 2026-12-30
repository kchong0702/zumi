use crate::domain::EventId;

pub(crate) enum Begin {
    Post(String),
    After(EventId),
}
