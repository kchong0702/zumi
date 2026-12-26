mod error;

use std::sync::Arc;

use axum::{
    Json, Router,
    body::Bytes,
    extract::{
        DefaultBodyLimit, Path, State,
        rejection::{BytesRejection, PathRejection},
    },
    http::{HeaderMap, header::CONTENT_TYPE},
    response::Redirect,
    routing::get,
};
use keycloak_auth::User;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::{
    auth::{Auth, Harness},
    mcp::RUN_ID,
    state::AppState,
    storage::{Storage, is_sha256},
};

use error::Error;

fn key(user: Uuid, hash: &str) -> String {
    format!("{user}/{hash}")
}

fn header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers.get(name).and_then(|value| value.to_str().ok())
}

fn id(headers: &HeaderMap, name: &str) -> Result<Uuid, Error> {
    header(headers, name)
        .and_then(|value| Uuid::parse_str(value).ok())
        .ok_or(Error::Invalid)
}

async fn keep_source(
    State(auth): State<Auth>,
    State(storage): State<Arc<Storage>>,
    _: Harness,
    hash: Result<Path<String>, PathRejection>,
    headers: HeaderMap,
    content: Result<Bytes, BytesRejection>,
) -> Result<Json<Value>, Error> {
    let Path(hash) = hash?;
    let user = id(&headers, "user-id")?;
    auth.check_run(id(&headers, RUN_ID)?, user).await?;
    let content = content?;

    if format!("{:x}", Sha256::digest(&content)) != hash {
        return Err(Error::Invalid);
    }

    storage
        .put(
            &key(user, &hash),
            header(&headers, CONTENT_TYPE.as_str()).unwrap_or("application/octet-stream"),
            content,
        )
        .await?;

    Ok(Json(json!({ "url": format!("/api/sources/{hash}") })))
}

async fn open_source(
    State(storage): State<Arc<Storage>>,
    user: User,
    hash: Result<Path<String>, PathRejection>,
) -> Result<Redirect, Error> {
    let Path(hash) = hash?;

    if !is_sha256(&hash) {
        return Err(Error::NotFound);
    }

    let link = storage
        .link(&key(user.id, &hash))
        .await?
        .ok_or(Error::NotFound)?;

    Ok(Redirect::temporary(link.as_str()))
}

pub(crate) fn router(max_bytes: usize) -> Router<AppState> {
    Router::new().route(
        "/api/sources/{hash}",
        get(open_source)
            .put(keep_source)
            .layer(DefaultBodyLimit::max(max_bytes)),
    )
}
