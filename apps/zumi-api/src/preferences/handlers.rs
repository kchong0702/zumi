use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::get,
};
use keycloak_auth::User;
use serde::Serialize;
use uuid::Uuid;
use validator::Validate;

use crate::{auth::Harness, domain::Settings, state::AppState};

use super::{domain::PreferencesChange, error::Error, service::Preferences};

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct DailyLimit {
    daily_limit: f64,
}

async fn preferences(
    State(preferences): State<Preferences>,
    user: User,
) -> Result<Json<Settings>, Error> {
    Ok(Json(
        preferences
            .settings(user.id)
            .await
            .map_err(Error::loading_settings)?,
    ))
}

async fn set_preferences(
    State(preferences): State<Preferences>,
    user: User,
    change: Result<Json<PreferencesChange>, JsonRejection>,
) -> Result<Json<Settings>, Error> {
    let Json(change) = change?;

    change.validate().map_err(|_| Error::Invalid)?;

    Ok(Json(
        preferences
            .change(user.id, |saved| saved.apply(change))
            .await
            .map_err(Error::applying_settings)?,
    ))
}

async fn daily_limit(
    State(preferences): State<Preferences>,
    _: Harness,
    user: Result<Path<Uuid>, PathRejection>,
) -> Result<Json<DailyLimit>, Error> {
    let Path(user) = user?;

    let settings = preferences
        .settings(user)
        .await
        .map_err(Error::loading_settings)?;

    Ok(Json(DailyLimit {
        daily_limit: settings.daily_limit,
    }))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/preferences", get(preferences).put(set_preferences))
        .route("/api/users/{user_id}/daily-limit", get(daily_limit))
}
