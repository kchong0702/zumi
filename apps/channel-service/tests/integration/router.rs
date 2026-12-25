use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use channel_service::router::router;
use serde_json::{Value, json};
use tower::ServiceExt;

#[tokio::test]
async fn answers_the_health_check() {
    let request = Request::get("/health").body(Body::empty()).unwrap();

    let response = router().oneshot(request).await.unwrap();

    assert_eq!(response.status(), StatusCode::OK);
    let body = to_bytes(response.into_body(), usize::MAX).await.unwrap();
    assert_eq!(
        serde_json::from_slice::<Value>(&body).unwrap(),
        json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") })
    );
}
