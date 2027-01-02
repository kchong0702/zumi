use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::{get, post, put},
};
use keycloak_auth::User;
use reqwest::Url;
use serde::Serialize;

use crate::{connections::Consent, state::AppState};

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

#[derive(Serialize)]
struct ConsentPage {
    url: Url,
}

async fn consent_page(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
    consent: Result<Json<Consent>, JsonRejection>,
) -> Result<Json<ConsentPage>, Error> {
    let Path(id) = id?;
    let Json(consent) = consent?;

    Ok(Json(ConsentPage {
        url: marketplace.consent_page(user.id, &id, &consent).await?,
    }))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/marketplace", get(items))
        .route("/api/marketplace/{id}", put(install).delete(remove))
        .route("/api/marketplace/{id}/authorization", post(consent_page))
}
