use std::sync::Arc;

use axum::{
    Router,
    body::{Body, to_bytes},
    http::{
        Request, StatusCode,
        header::{AUTHORIZATION, WWW_AUTHENTICATE},
    },
    routing::get,
};
use keycloak_auth::User;
use tower::ServiceExt;

use crate::support::{keycloak, sign, start_fake};

async fn whoami(user: User) -> String {
    user.id.to_string()
}

#[tokio::test]
async fn the_user_extractor_checks_the_bearer_header() {
    let keycloak = Arc::new(keycloak(&start_fake(None).await));
    let app = Router::new().route("/me", get(whoami)).with_state(keycloak);

    let missing = app
        .clone()
        .oneshot(Request::get("/me").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(missing.status(), StatusCode::UNAUTHORIZED);
    assert_eq!(missing.headers()[WWW_AUTHENTICATE], "Bearer");

    let request = Request::get("/me")
        .header(AUTHORIZATION, format!("Bearer {}", sign(|_| {})))
        .body(Body::empty())
        .unwrap();
    let signed_in = app.oneshot(request).await.unwrap();
    assert_eq!(signed_in.status(), StatusCode::OK);
    let body = to_bytes(signed_in.into_body(), usize::MAX).await.unwrap();
    assert_eq!(body, "6f1c1b0e-7a52-4a43-9c47-0a6b7a1f2e10");
}
