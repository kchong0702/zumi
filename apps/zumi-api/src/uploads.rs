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
    routing::{delete, get, post},
};
use keycloak_auth::User;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::{
    config::Uploads,
    state::AppState,
    storage::{Storage, is_sha256},
};

use error::Error;

const HTML: &str = "text/html";
const WORD: &str = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
const WORD_BODY: &[u8] = b"word/document.xml";

fn key(user: Uuid, hash: &str) -> String {
    format!("uploads/{user}/{hash}")
}

fn picture(content: &[u8]) -> Option<&'static str> {
    match content {
        [0x89, b'P', b'N', b'G', b'\r', b'\n', 0x1a, b'\n', ..] => Some("image/png"),
        [0xff, 0xd8, 0xff, ..] => Some("image/jpeg"),
        [b'G', b'I', b'F', b'8', b'7' | b'9', b'a', ..] => Some("image/gif"),
        [
            b'R',
            b'I',
            b'F',
            b'F',
            _,
            _,
            _,
            _,
            b'W',
            b'E',
            b'B',
            b'P',
            ..,
        ] => Some("image/webp"),
        _ => None,
    }
}

fn is_word(content: &[u8]) -> bool {
    content.starts_with(b"PK\x03\x04")
        && content
            .windows(WORD_BODY.len())
            .any(|part| part == WORD_BODY)
}

fn document(content: &[u8], html: bool) -> Option<&'static str> {
    if content.starts_with(b"%PDF-") {
        return Some("application/pdf");
    }

    if is_word(content) {
        return Some(WORD);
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
    State(limits): State<Uploads>,
    user: User,
    headers: HeaderMap,
    content: Result<Bytes, BytesRejection>,
) -> Result<Json<Value>, Error> {
    let content = content?;

    let html = headers
        .get(CONTENT_TYPE)
        .is_some_and(|declared| declared == HTML);

    let media_type = match picture(&content) {
        Some(_) if content.len() > limits.max_picture_bytes => return Err(Error::TooLarge),
        Some(picture) => picture,
        None => document(&content, html).ok_or(Error::Unsupported)?,
    };

    let hash = format!("{:x}", Sha256::digest(&content));

    storage
        .put(&key(user.id, &hash), media_type, content)
        .await?;

    Ok(Json(json!({ "sha256": hash, "mediaType": media_type })))
}

fn valid(hash: Result<Path<String>, PathRejection>) -> Result<String, Error> {
    let Path(hash) = hash?;

    if !is_sha256(&hash) {
        return Err(Error::NotFound);
    }

    Ok(hash)
}

async fn content(
    storage: &Storage,
    user: Uuid,
    hash: Result<Path<String>, PathRejection>,
) -> Result<Response, Error> {
    let file = storage
        .get(&key(user, &valid(hash)?))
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

pub(crate) async fn read_upload(
    State(storage): State<Arc<Storage>>,
    Extension(user): Extension<User>,
    hash: Result<Path<String>, PathRejection>,
) -> Result<Response, Error> {
    content(&storage, user.id, hash).await
}

async fn open_upload(
    State(storage): State<Arc<Storage>>,
    user: User,
    hash: Result<Path<String>, PathRejection>,
) -> Result<Response, Error> {
    content(&storage, user.id, hash).await
}

async fn delete_upload(
    State(storage): State<Arc<Storage>>,
    user: User,
    hash: Result<Path<String>, PathRejection>,
) -> Result<Json<Value>, Error> {
    let hash = valid(hash)?;
    storage.delete(&key(user.id, &hash)).await?;

    Ok(Json(json!({ "sha256": hash })))
}

pub(crate) fn router(max_bytes: usize) -> Router<AppState> {
    Router::new()
        .route(
            "/api/uploads",
            post(keep_upload).layer(DefaultBodyLimit::max(max_bytes)),
        )
        .route("/api/uploads/{hash}", delete(delete_upload))
        .route("/api/uploads/{hash}/content", get(open_upload))
}
