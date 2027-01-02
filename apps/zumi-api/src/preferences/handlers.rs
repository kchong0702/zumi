use std::sync::Arc;

use axum::{
    Json, Router,
    extract::{
        FromRef, FromRequestParts, Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::request::Parts,
    routing::{get, put},
};
use keycloak_auth::User;
use uuid::Uuid;
use validator::Validate;

use crate::{
    auth::{self, Auth},
    domain::Settings,
    state::AppState,
};

use super::{
    domain::{PreferencesChange, is_tool_name},
    error::Error,
    service::Preferences,
};

struct ChannelService;

impl<S: Sync> FromRequestParts<S> for ChannelService
where
    Arc<Auth>: FromRef<S>,
    Preferences: FromRef<S>,
{
    type Rejection = auth::Error;

    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, auth::Error> {
        let client = auth::client_of(parts, &Arc::<Auth>::from_ref(state)).await?;

        if client == Preferences::from_ref(state).channel_client_id {
            Ok(Self)
        } else {
            Err(auth::Error::Forbidden)
        }
    }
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

async fn user_settings(
    State(preferences): State<Preferences>,
    _: ChannelService,
    user: Result<Path<Uuid>, PathRejection>,
) -> Result<Json<Settings>, Error> {
    let Path(user) = user?;

    Ok(Json(
        preferences
            .settings(user)
            .await
            .map_err(Error::loading_settings)?,
    ))
}

async fn always_allow(
    State(preferences): State<Preferences>,
    _: ChannelService,
    path: Result<Path<(Uuid, String)>, PathRejection>,
) -> Result<Json<Vec<String>>, Error> {
    let Path((user, tool)) = path?;

    if !is_tool_name(&tool) {
        return Err(Error::NotFound);
    }

    let settings = preferences
        .change(user, |saved| saved.always_allow(&tool))
        .await
        .map_err(Error::adding_always_allowed)?;

    Ok(Json(settings.always_allowed_tools))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/preferences", get(preferences).put(set_preferences))
        .route("/api/users/{user_id}/settings", get(user_settings))
        .route(
            "/api/users/{user_id}/always-allowed/{tool}",
            put(always_allow),
        )
}
