use std::sync::Arc;

use axum::{Json, Router, extract::State, routing::get};
use keycloak_auth::User;
use reqwest::Method;

use crate::{
    clients::harness::{Error, Harness},
    state::AppState,
};

use super::domain::UsageSummary;

async fn usage(
    State(harness): State<Arc<Harness>>,
    user: User,
) -> Result<Json<UsageSummary>, Error> {
    let request = harness.request(Method::GET, "usage");

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::loading_usage)?,
    ))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new().route("/api/usage", get(usage))
}
