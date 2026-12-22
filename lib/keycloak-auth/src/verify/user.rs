use time::OffsetDateTime;
use uuid::Uuid;

use crate::AccessToken;

#[derive(Debug, Clone)]
pub struct User {
    pub id: Uuid,
    pub token: AccessToken,
    pub expires_at: OffsetDateTime,
    pub scopes: Vec<String>,
}
