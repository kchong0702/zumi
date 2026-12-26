use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
};

use axum::{
    Router,
    body::Bytes,
    extract::{Path, RawQuery, State},
    http::{HeaderMap, StatusCode, header::CONTENT_TYPE},
    response::{IntoResponse, Response},
    routing::get,
};
use tokio::net::TcpListener;

#[derive(Default)]
pub struct FakeBucket {
    pub url: String,
    objects: Mutex<HashMap<String, (String, Bytes)>>,
}

fn signed(query: Option<&str>) -> bool {
    query.is_some_and(|query| {
        query.contains("X-Amz-Signature=") && query.contains("X-Amz-Expires=300")
    })
}

async fn put_object(
    State(bucket): State<Arc<FakeBucket>>,
    Path(key): Path<String>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
    content: Bytes,
) -> StatusCode {
    if !signed(query.as_deref()) {
        return StatusCode::FORBIDDEN;
    }

    let media_type = headers[CONTENT_TYPE].to_str().unwrap().to_owned();

    bucket
        .objects
        .lock()
        .unwrap()
        .insert(key, (media_type, content));

    StatusCode::OK
}

async fn get_object(
    State(bucket): State<Arc<FakeBucket>>,
    Path(key): Path<String>,
    RawQuery(query): RawQuery,
) -> Response {
    if !signed(query.as_deref()) {
        return StatusCode::FORBIDDEN.into_response();
    }

    match bucket.objects.lock().unwrap().get(&key).cloned() {
        Some((media_type, content)) => ([(CONTENT_TYPE, media_type)], content).into_response(),
        None => StatusCode::NOT_FOUND.into_response(),
    }
}

async fn delete_object(
    State(bucket): State<Arc<FakeBucket>>,
    Path(key): Path<String>,
    RawQuery(query): RawQuery,
) -> StatusCode {
    if !signed(query.as_deref()) {
        return StatusCode::FORBIDDEN;
    }

    bucket.objects.lock().unwrap().remove(&key);

    StatusCode::NO_CONTENT
}

impl FakeBucket {
    pub async fn start() -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let bucket = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            ..Self::default()
        });

        let router = Router::new()
            .route(
                "/zumi-sources/{*key}",
                get(get_object).put(put_object).delete(delete_object),
            )
            .with_state(Arc::clone(&bucket));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        bucket
    }

    pub fn objects(&self) -> usize {
        self.objects.lock().unwrap().len()
    }
}
