use uuid::Uuid;

pub(super) fn key(user: Uuid, hash: &str) -> String {
    format!("{user}/{hash}")
}
