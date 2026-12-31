use std::sync::Arc;

use axum::{Json, Router, extract::State, routing::get};
use keycloak_auth::User;
use reqwest::Method;

use crate::{
    clients::harness::{Error, Harness},
    preferences::Preferences,
    state::AppState,
};

use super::domain::UsageSummary;

async fn usage(
    State(harness): State<Arc<Harness>>,
    State(preferences): State<Preferences>,
    user: User,
) -> Result<Json<UsageSummary>, Error> {
    let request = harness.request(Method::GET, "usage");

    let mut summary: UsageSummary = harness
        .send(&user, request)
        .await
        .map_err(Error::loading_usage)?;

    summary.default_daily_limit = preferences.default_daily_limit();

    Ok(Json(summary))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new().route("/api/usage", get(usage))
}
