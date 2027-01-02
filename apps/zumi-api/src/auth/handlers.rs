use std::sync::Arc;

use axum::{
    Json, Router,
    extract::{
        FromRef, FromRequestParts, Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::{HeaderMap, StatusCode, request::Parts},
    routing::{post, put},
};
use keycloak_auth::{User, VerifyError};
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;
use uuid::Uuid;

use crate::state::AppState;

use super::{
    domain::{bearer, digest},
    error::{Error, KeycloakError},
    service::Auth,
};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct SignInRequest {
    code: String,
    code_verifier: String,
    redirect_uri: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SignedIn {
    session_token: String,
    access_token: String,
    expires_in: u64,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct AppToken {
    access_token: String,
    expires_in: u64,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct RunTokenRequest {
    run_id: Uuid,
    user_id: Uuid,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RunToken {
    access_token: String,
    expires_in: u64,
    scope: String,
}

pub(crate) async fn client_of(parts: &Parts, auth: &Auth) -> Result<String, Error> {
    let token = bearer(&parts.headers).ok_or(Error::Caller(VerifyError::MissingBearer))?;

    auth.keycloak
        .verify_client(token)
        .await
        .map_err(Error::Caller)
}

pub(crate) struct Harness;

impl<S: Sync> FromRequestParts<S> for Harness
where
    Arc<Auth>: FromRef<S>,
{
    type Rejection = Error;

    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, Error> {
        let auth = Arc::<Auth>::from_ref(state);

        if client_of(parts, &auth).await? == auth.runs.client_id {
            Ok(Self)
        } else {
            Err(Error::Forbidden)
        }
    }
}

async fn sign_in(
    State(auth): State<Arc<Auth>>,
    request: Result<Json<SignInRequest>, JsonRejection>,
) -> Result<Json<SignedIn>, Error> {
    let Json(request) = request?;

    let signed_in = auth
        .broker
        .tokens(&[
            ("grant_type", "authorization_code"),
            ("code", &request.code),
            ("code_verifier", &request.code_verifier),
            ("redirect_uri", &request.redirect_uri),
        ])
        .await
        .map_err(|error| error.refused_as(Error::CodeRefused))?;

    let offline_token = signed_in
        .refresh_token
        .ok_or(KeycloakError::NoRefreshToken)?;

    let kept = auth.keep_sign_in(&signed_in.scope, &offline_token).await;

    if kept.is_err()
        && let Err(error) = auth.broker.revoke(&offline_token).await
    {
        tracing::warn!(%error, "the offline token of a refused sign-in could not be revoked");
    }

    let (session_token, app) = kept?;

    Ok(Json(SignedIn {
        session_token,
        access_token: app.access_token,
        expires_in: app.expires_in,
    }))
}

async fn app_token(
    State(auth): State<Arc<Auth>>,
    headers: HeaderMap,
) -> Result<Json<AppToken>, Error> {
    let session_token = bearer(&headers).ok_or(Error::Unauthorized)?;

    let mut session = auth
        .sessions
        .find_by_token_hash(&digest(session_token))
        .await?
        .ok_or(Error::Unauthorized)?;

    session.extend(OffsetDateTime::now_utc(), auth.session_idle);

    if !auth.sessions.update(&session).await? {
        return Err(Error::Unauthorized);
    }

    let offline_token = auth
        .open(session.user_id, &session.offline_token)
        .ok_or(Error::Unauthorized)?;

    let app = auth
        .broker
        .refresh(&offline_token, &auth.app_scope)
        .await
        .map_err(|error| error.refused_as(Error::Unauthorized))?;

    auth.keep(
        session.user_id,
        &session.offline_token.ciphertext,
        app.refresh_token.as_deref(),
    )
    .await;

    Ok(Json(AppToken {
        access_token: app.access_token,
        expires_in: app.expires_in,
    }))
}

async fn sign_out(State(auth): State<Arc<Auth>>, headers: HeaderMap) -> Result<StatusCode, Error> {
    let session_token = bearer(&headers).ok_or(Error::Unauthorized)?;

    auth.sessions.delete(&digest(session_token)).await?;

    Ok(StatusCode::NO_CONTENT)
}

async fn start_run(
    State(auth): State<Arc<Auth>>,
    user: User,
    run: Result<Path<Uuid>, PathRejection>,
) -> Result<StatusCode, Error> {
    let Path(run) = run?;

    let scope = auth.runs.scopes.join(" ");

    if auth.offline_tokens.find_by_user(user.id).await?.is_none() {
        return Err(Error::SignInNeeded);
    }

    auth.run_grants.insert(run, user.id, &scope).await?;

    if auth
        .run_grants
        .find(run, auth.runs.max_age)
        .await?
        .is_some_and(|grant| grant.user_id == user.id)
    {
        Ok(StatusCode::NO_CONTENT)
    } else {
        Err(Error::NotFound)
    }
}

async fn run_token(
    State(auth): State<Arc<Auth>>,
    _: Harness,
    request: Result<Json<RunTokenRequest>, JsonRejection>,
) -> Result<Json<RunToken>, Error> {
    let Json(RunTokenRequest { run_id, user_id }) = request?;

    let run = auth
        .run_grants
        .find(run_id, auth.runs.max_age)
        .await?
        .filter(|grant| grant.user_id == user_id)
        .ok_or(Error::NotFound)?;

    if !run.active {
        return Err(Error::RunEnded);
    }

    let sealed = run.offline_token.ok_or(Error::AccessEnded)?;

    let offline_token = auth.open(user_id, &sealed).ok_or(Error::AccessEnded)?;

    let token = auth
        .broker
        .refresh(&offline_token, &format!("openid {}", run.scope))
        .await
        .map_err(|error| error.refused_as(Error::AccessEnded))?;

    auth.keep(user_id, &sealed.ciphertext, token.refresh_token.as_deref())
        .await;

    Ok(Json(RunToken {
        access_token: token.access_token,
        expires_in: token.expires_in,
        scope: run.scope,
    }))
}

async fn end_run(
    State(auth): State<Arc<Auth>>,
    _: Harness,
    run: Result<Path<Uuid>, PathRejection>,
) -> Result<StatusCode, Error> {
    let Path(run) = run?;

    if let Some(mut grant) = auth.run_grants.find(run, auth.runs.max_age).await? {
        grant.end(OffsetDateTime::now_utc());

        auth.run_grants.update(&grant).await?;
    }

    Ok(StatusCode::NO_CONTENT)
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/auth/session", post(sign_in))
        .route("/api/auth/token", post(app_token))
        .route("/api/auth/logout", post(sign_out))
        .route("/api/runs/{run_id}", put(start_run).delete(end_run))
        .route("/api/run-tokens", post(run_token))
}
