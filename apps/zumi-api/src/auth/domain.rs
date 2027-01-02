use std::time::Duration;

use axum::http::{HeaderMap, header::AUTHORIZATION};
use sha2::{Digest, Sha256};
use time::OffsetDateTime;
use uuid::Uuid;

pub(crate) struct SealedToken {
    pub(crate) ciphertext: Vec<u8>,
    pub(crate) nonce: Vec<u8>,
}

pub(crate) struct Session {
    pub(crate) user_id: Uuid,
    pub(crate) token_hash: Vec<u8>,
    pub(crate) last_used_at: OffsetDateTime,
    pub(crate) expires_at: OffsetDateTime,
    pub(crate) offline_token: SealedToken,
}

impl Session {
    pub(crate) fn extend(&mut self, now: OffsetDateTime, idle: Duration) {
        self.last_used_at = now;
        self.expires_at = now + idle;
    }
}

pub(crate) struct RunGrant {
    pub(crate) id: Uuid,
    pub(crate) user_id: Uuid,
    pub(crate) scope: String,
    pub(crate) active: bool,
    pub(crate) ended_at: Option<OffsetDateTime>,
    pub(crate) offline_token: Option<SealedToken>,
}

impl RunGrant {
    pub(crate) fn end(&mut self, now: OffsetDateTime) {
        self.ended_at.get_or_insert(now);
        self.active = false;
    }
}

pub(crate) fn bearer(headers: &HeaderMap) -> Option<&str> {
    headers
        .get(AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.strip_prefix("Bearer "))
}

pub(crate) fn digest(session_token: &str) -> Vec<u8> {
    Sha256::digest(session_token.as_bytes()).to_vec()
}
