mod error;

use std::sync::Arc;

use axum::{
    Extension, Json, Router,
    body::{Body, Bytes},
    extract::{
        DefaultBodyLimit, Path, State,
        rejection::{BytesRejection, PathRejection},
    },
    http::{HeaderMap, HeaderValue, header::CONTENT_TYPE},
    response::{IntoResponse, Response},
    routing::post,
};
use keycloak_auth::User;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::{
    state::AppState,
    storage::{Storage, is_sha256},
};

use error::Error;

const HTML: &str = "text/html";

fn key(user: Uuid, hash: &str) -> String {
    format!("uploads/{user}/{hash}")
}

fn media_type(content: &[u8], html: bool) -> Option<&'static str> {
    if content.starts_with(b"%PDF-") {
        return Some("application/pdf");
    }

    let text = std::str::from_utf8(content).ok()?;

    if text.trim().is_empty() || text.contains('\0') {
        return None;
    }

    Some(if html {
        HTML
    } else {
        "text/plain; charset=utf-8"
    })
}

async fn keep_upload(
    State(storage): State<Arc<Storage>>,
    user: User,
    headers: HeaderMap,
    content: Result<Bytes, BytesRejection>,
) -> Result<Json<Value>, Error> {
    let content = content?;

    let html = headers
        .get(CONTENT_TYPE)
        .is_some_and(|declared| declared == HTML);

    let media_type = media_type(&content, html).ok_or(Error::Unsupported)?;
    let hash = format!("{:x}", Sha256::digest(&content));

    storage
        .put(&key(user.id, &hash), media_type, content)
        .await?;

    Ok(Json(json!({ "sha256": hash })))
}

pub(crate) async fn read_upload(
    State(storage): State<Arc<Storage>>,
    Extension(user): Extension<User>,
    hash: Result<Path<String>, PathRejection>,
) -> Result<Response, Error> {
    let Path(hash) = hash?;

    if !is_sha256(&hash) {
        return Err(Error::NotFound);
    }

    let file = storage
        .get(&key(user.id, &hash))
        .await?
        .ok_or(Error::NotFound)?;

    let media_type = file
        .headers()
        .get(CONTENT_TYPE)
        .cloned()
        .unwrap_or(HeaderValue::from_static("application/octet-stream"));

    Ok((
        [(CONTENT_TYPE, media_type)],
        Body::from_stream(file.bytes_stream()),
    )
        .into_response())
}

pub(crate) fn router(max_bytes: usize) -> Router<AppState> {
    Router::new().route(
        "/api/uploads",
        post(keep_upload).layer(DefaultBodyLimit::max(max_bytes)),
    )
}
