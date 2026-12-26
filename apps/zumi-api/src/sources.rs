mod error;

use std::{sync::Arc, time::Duration};

use axum::{
    Json, Router,
    body::Bytes,
    extract::{
        DefaultBodyLimit, Path, State,
        rejection::{BytesRejection, PathRejection},
    },
    http::{HeaderMap, StatusCode, header::CONTENT_TYPE},
    response::Redirect,
    routing::get,
};
use keycloak_auth::User;
use rusty_s3::{Bucket, BucketError, Credentials, S3Action, UrlStyle};
use secrecy::ExposeSecret;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::{
    auth::{Auth, Harness},
    config,
    mcp::RUN_ID,
    state::AppState,
};

use error::Error;

struct Store {
    http: reqwest::Client,
    bucket: Bucket,
    credentials: Credentials,
    link_ttl: Duration,
    upload_timeout: Duration,
}

#[derive(Clone)]
pub(crate) struct Sources {
    auth: Auth,
    store: Arc<Store>,
}

impl Sources {
    pub(crate) fn new(
        auth: Auth,
        http: reqwest::Client,
        config: config::Sources,
    ) -> Result<Self, BucketError> {
        Ok(Self {
            auth,
            store: Arc::new(Store {
                http,
                bucket: Bucket::new(config.url, UrlStyle::Path, config.bucket, config.region)?,
                credentials: Credentials::new(
                    config.access_key_id,
                    config.secret_access_key.expose_secret(),
                ),
                link_ttl: config.link_ttl,
                upload_timeout: config.upload_timeout,
            }),
        })
    }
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
    State(sources): State<Sources>,
    _: Harness,
    hash: Result<Path<String>, PathRejection>,
    headers: HeaderMap,
    content: Result<Bytes, BytesRejection>,
) -> Result<Json<Value>, Error> {
    let Path(hash) = hash?;
    let user = id(&headers, "user-id")?;
    sources.auth.check_run(id(&headers, RUN_ID)?, user).await?;
    let content = content?;

    if format!("{:x}", Sha256::digest(&content)) != hash {
        return Err(Error::Invalid);
    }

    let store = &sources.store;

    let upload = store
        .bucket
        .put_object(Some(&store.credentials), &format!("{user}/{hash}"))
        .sign(store.link_ttl);

    let response = store
        .http
        .put(upload)
        .header(
            CONTENT_TYPE,
            header(&headers, "content-type").unwrap_or("application/octet-stream"),
        )
        .timeout(store.upload_timeout)
        .body(content)
        .send()
        .await?;

    if !response.status().is_success() {
        return Err(Error::Refused(response.status()));
    }

    Ok(Json(json!({ "url": format!("/api/sources/{hash}") })))
}

async fn open_source(
    State(sources): State<Sources>,
    user: User,
    hash: Result<Path<String>, PathRejection>,
) -> Result<Redirect, Error> {
    let Path(hash) = hash?;

    if hash.len() != 64 || !hash.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(Error::NotFound);
    }

    let store = &sources.store;
    let object = format!("{}/{hash}", user.id);

    let found = store
        .http
        .head(
            store
                .bucket
                .head_object(Some(&store.credentials), &object)
                .sign(store.link_ttl),
        )
        .send()
        .await?
        .status();

    match found {
        status if status.is_success() => Ok(Redirect::temporary(
            store
                .bucket
                .get_object(Some(&store.credentials), &object)
                .sign(store.link_ttl)
                .as_str(),
        )),
        StatusCode::NOT_FOUND => Err(Error::NotFound),
        status => Err(Error::Refused(status)),
    }
}

pub(crate) fn router(max_bytes: usize) -> Router<AppState> {
    Router::new().route(
        "/api/sources/{hash}",
        get(open_source)
            .put(keep_source)
            .layer(DefaultBodyLimit::max(max_bytes)),
    )
}
