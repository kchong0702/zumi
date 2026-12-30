use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::{get, put},
};
use keycloak_auth::User;

use crate::state::AppState;

use super::{
    domain::{Approval, Listed},
    error::Error,
    service::Marketplace,
};

async fn items(
    State(marketplace): State<Marketplace>,
    user: User,
) -> Result<Json<Vec<Listed>>, Error> {
    Ok(Json(marketplace.list(user.id).await?))
}

async fn install(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
    approval: Result<Json<Approval>, JsonRejection>,
) -> Result<Json<Listed>, Error> {
    let Path(id) = id?;
    let Json(approval) = approval?;

    Ok(Json(marketplace.install(user.id, &id, approval).await?))
}

async fn remove(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
) -> Result<Json<Listed>, Error> {
    let Path(id) = id?;

    Ok(Json(marketplace.remove(user.id, &id).await?))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/marketplace", get(items))
        .route("/api/marketplace/{id}", put(install).delete(remove))
}
