use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::{get, patch},
};
use keycloak_auth::User;
use uuid::Uuid;

use crate::state::AppState;

use super::{
    domain::{Schedule, VersionedChange},
    error::Error,
    service::Schedules,
};

async fn schedules(
    State(schedules): State<Schedules>,
    user: User,
) -> Result<Json<Vec<Schedule>>, Error> {
    let mut found = schedules.list(user.id).await?;

    if let Err(error) = schedules.settle(&user, &mut found).await {
        tracing::warn!(%error, "how jobs ended could not be read");
    }

    Ok(Json(found))
}

async fn change_schedule(
    State(schedules): State<Schedules>,
    user: User,
    id: Result<Path<Uuid>, PathRejection>,
    change: Result<Json<VersionedChange>, JsonRejection>,
) -> Result<Json<Schedule>, Error> {
    let Path(id) = id?;
    let Json(VersionedChange { version, change }) = change?;

    Ok(Json(
        schedules.change(user.id, id, change, Some(version)).await?,
    ))
}

async fn delete_schedule(
    State(schedules): State<Schedules>,
    user: User,
    id: Result<Path<Uuid>, PathRejection>,
) -> Result<Json<Schedule>, Error> {
    let Path(id) = id?;

    Ok(Json(schedules.delete(user.id, id).await?))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/schedules", get(self::schedules))
        .route(
            "/api/schedules/{id}",
            patch(change_schedule).delete(delete_schedule),
        )
}
