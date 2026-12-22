use std::sync::Arc;

use axum::{
    extract::{FromRef, FromRequestParts},
    http::{header::AUTHORIZATION, request::Parts},
};
use time::OffsetDateTime;
use uuid::Uuid;

use crate::{AccessToken, Keycloak, VerifyError};

#[derive(Debug, Clone)]
pub struct User {
    pub id: Uuid,
    pub token: AccessToken,
    pub expires_at: OffsetDateTime,
    pub scopes: Vec<String>,
}

impl<S> FromRequestParts<S> for User
where
    S: Send + Sync,
    Arc<Keycloak>: FromRef<S>,
{
    type Rejection = VerifyError;

    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, Self::Rejection> {
        let token = parts
            .headers
            .get(AUTHORIZATION)
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.strip_prefix("Bearer "))
            .ok_or(VerifyError::MissingBearer)?;
        Arc::<Keycloak>::from_ref(state).verify(token).await
    }
}
