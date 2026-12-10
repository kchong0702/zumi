mod error;

use std::{sync::Arc, time::Duration};

use aes_gcm::{
    Aes256Gcm, KeyInit, Nonce,
    aead::{Aead, Payload},
};
use axum::{
    Json, Router,
    extract::{
        FromRef, FromRequestParts, Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::{HeaderMap, StatusCode, header::AUTHORIZATION, request::Parts},
    routing::{post, put},
};
use base64::{Engine, prelude::BASE64_URL_SAFE_NO_PAD};
use keycloak_auth::{Keycloak, User, VerifyError};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use sqlx::PgPool;
use uuid::Uuid;

use crate::config;

use error::{Error, KeycloakError};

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
struct StartRun {
    agent: String,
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

#[derive(sqlx::FromRow)]
struct Run {
    scope: String,
    active: bool,
    ciphertext: Option<Vec<u8>>,
    nonce: Option<Vec<u8>>,
}

#[derive(Deserialize)]
struct Tokens {
    access_token: String,
    expires_in: u64,
    refresh_token: Option<String>,
    #[serde(default)]
    scope: String,
}

#[derive(Deserialize)]
struct Refusal {
    error: String,
}

struct Broker {
    http: reqwest::Client,
    endpoint: String,
    client_id: String,
    client_secret: String,
    cipher: Aes256Gcm,
    app_scope: String,
    session_idle: Duration,
    runs: config::Runs,
}

impl Broker {
    async fn post(
        &self,
        path: &str,
        form: &[(&str, &str)],
    ) -> Result<reqwest::Response, KeycloakError> {
        let credentials = [
            ("client_id", self.client_id.as_str()),
            ("client_secret", self.client_secret.as_str()),
        ];
        let response = self
            .http
            .post(format!("{}/{path}", self.endpoint))
            .form(&[&credentials[..], form].concat())
            .send()
            .await?;
        let status = response.status();
        if status.is_success() {
            return Ok(response);
        }
        let error = response
            .json::<Refusal>()
            .await
            .map_or_else(|_| String::new(), |refusal| refusal.error);
        Err(KeycloakError::Refused { status, error })
    }

    async fn tokens(&self, form: &[(&str, &str)]) -> Result<Tokens, KeycloakError> {
        Ok(self.post("token", form).await?.json().await?)
    }

    async fn refresh(&self, offline_token: &str, scope: &str) -> Result<Tokens, KeycloakError> {
        self.tokens(&[
            ("grant_type", "refresh_token"),
            ("refresh_token", offline_token),
            ("scope", scope),
        ])
        .await
    }

    async fn revoke(&self, offline_token: &str) -> Result<(), KeycloakError> {
        self.post(
            "revoke",
            &[
                ("token", offline_token),
                ("token_type_hint", "refresh_token"),
            ],
        )
        .await?;
        Ok(())
    }

    fn seal(&self, user: Uuid, offline_token: &str) -> Result<(Vec<u8>, [u8; 12]), Error> {
        let nonce: [u8; 12] = rand::random();
        let ciphertext = self
            .cipher
            .encrypt(
                &Nonce::from(nonce),
                Payload {
                    msg: offline_token.as_bytes(),
                    aad: user.as_bytes(),
                },
            )
            .map_err(|_| Error::Seal)?;
        Ok((ciphertext, nonce))
    }

    fn open(&self, user: Uuid, ciphertext: &[u8], nonce: &[u8]) -> Option<String> {
        let opened = <[u8; 12]>::try_from(nonce)
            .ok()
            .and_then(|nonce| {
                self.cipher
                    .decrypt(
                        &Nonce::from(nonce),
                        Payload {
                            msg: ciphertext,
                            aad: user.as_bytes(),
                        },
                    )
                    .ok()
            })
            .and_then(|plain| String::from_utf8(plain).ok());
        if opened.is_none() {
            tracing::error!(%user, "an offline token could not be decrypted");
        }
        opened
    }
}

#[derive(Clone)]
pub(crate) struct Auth {
    keycloak: Arc<Keycloak>,
    pool: PgPool,
    broker: Arc<Broker>,
}

impl FromRef<Auth> for Arc<Keycloak> {
    fn from_ref(auth: &Auth) -> Self {
        Arc::clone(&auth.keycloak)
    }
}

impl Auth {
    pub(crate) fn new(
        keycloak: Arc<Keycloak>,
        pool: PgPool,
        http: reqwest::Client,
        endpoint: String,
        sign_in: config::SignIn,
        runs: config::Runs,
    ) -> Self {
        Self {
            keycloak,
            pool,
            broker: Arc::new(Broker {
                http,
                endpoint,
                client_id: sign_in.client_id,
                client_secret: sign_in.client_secret,
                cipher: Aes256Gcm::new(&sign_in.token_key.0.into()),
                app_scope: sign_in.app_scope,
                session_idle: sign_in.session_idle,
                runs,
            }),
        }
    }

    async fn keep(&self, user: Uuid, stored: &[u8], refreshed: Option<&str>) {
        let Some(refreshed) = refreshed else {
            return;
        };
        let Ok((ciphertext, nonce)) = self.broker.seal(user, refreshed) else {
            tracing::error!(%user, "a refreshed offline token could not be encrypted");
            return;
        };
        if let Err(error) = sqlx::query(
            "UPDATE offline_tokens SET ciphertext = $3, nonce = $4, updated_at = now() \
             WHERE user_id = $1 AND ciphertext = $2",
        )
        .bind(user)
        .bind(stored)
        .bind(ciphertext)
        .bind(nonce.as_slice())
        .execute(&self.pool)
        .await
        {
            tracing::warn!(%error, %user, "a refreshed offline token could not be stored");
        }
    }
}

pub(crate) async fn run_active(
    pool: &PgPool,
    run: Uuid,
    user: Uuid,
    max_age: Duration,
) -> Result<Option<bool>, sqlx::Error> {
    sqlx::query_scalar(
        "SELECT ended_at IS NULL AND created_at > now() - $3 FROM runs \
         WHERE id = $1 AND user_id = $2",
    )
    .bind(run)
    .bind(user)
    .bind(max_age)
    .fetch_optional(pool)
    .await
}

fn bearer(headers: &HeaderMap) -> Option<&str> {
    headers
        .get(AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.strip_prefix("Bearer "))
}

fn digest(session_token: &str) -> Vec<u8> {
    Sha256::digest(session_token.as_bytes()).to_vec()
}

struct Harness;

impl FromRequestParts<Auth> for Harness {
    type Rejection = Error;

    async fn from_request_parts(parts: &mut Parts, auth: &Auth) -> Result<Self, Error> {
        let token = bearer(&parts.headers).ok_or(Error::Caller(VerifyError::MissingBearer))?;
        let client = auth
            .keycloak
            .verify_client(token)
            .await
            .map_err(Error::Caller)?;
        if client == auth.broker.runs.harness_client_id {
            Ok(Self)
        } else {
            Err(Error::Forbidden)
        }
    }
}

async fn keep_sign_in(
    auth: &Auth,
    scope: &str,
    offline_token: &str,
) -> Result<Json<SignedIn>, Error> {
    let broker = &auth.broker;
    let granted: Vec<&str> = scope.split_whitespace().collect();
    if !broker
        .runs
        .scopes
        .values()
        .flatten()
        .map(String::as_str)
        .chain(["offline_access"])
        .all(|scope| granted.contains(&scope))
    {
        return Err(Error::CodeRefused);
    }
    let app = broker
        .refresh(offline_token, &broker.app_scope)
        .await
        .map_err(|error| error.refused_as(Error::CodeRefused))?;
    let user = auth
        .keycloak
        .verify(&app.access_token)
        .await
        .map_err(Error::AppToken)?
        .id;
    let (ciphertext, nonce) = broker.seal(user, offline_token)?;
    let session_token = BASE64_URL_SAFE_NO_PAD.encode(rand::random::<[u8; 32]>());
    let mut transaction = auth.pool.begin().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))")
        .bind(user)
        .execute(&mut *transaction)
        .await?;
    let replaced: Option<(Vec<u8>, Vec<u8>)> =
        sqlx::query_as("SELECT ciphertext, nonce FROM offline_tokens WHERE user_id = $1")
            .bind(user)
            .fetch_optional(&mut *transaction)
            .await?;
    sqlx::query(
        "INSERT INTO offline_tokens (user_id, ciphertext, nonce) VALUES ($1, $2, $3) \
         ON CONFLICT (user_id) DO UPDATE SET ciphertext = $2, nonce = $3, updated_at = now()",
    )
    .bind(user)
    .bind(ciphertext)
    .bind(nonce.as_slice())
    .execute(&mut *transaction)
    .await?;
    sqlx::query(
        "INSERT INTO app_sessions (user_id, token_hash, expires_at) VALUES ($1, $2, now() + $3)",
    )
    .bind(user)
    .bind(digest(&session_token))
    .bind(broker.session_idle)
    .execute(&mut *transaction)
    .await?;
    transaction.commit().await?;
    if let Some(replaced) =
        replaced.and_then(|(ciphertext, nonce)| broker.open(user, &ciphertext, &nonce))
        && let Err(error) = broker.revoke(&replaced).await
    {
        tracing::warn!(%error, %user, "the replaced offline token could not be revoked");
    }
    Ok(Json(SignedIn {
        session_token,
        access_token: app.access_token,
        expires_in: app.expires_in,
    }))
}

async fn sign_in(
    State(auth): State<Auth>,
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
    let kept = keep_sign_in(&auth, &signed_in.scope, &offline_token).await;
    if kept.is_err()
        && let Err(error) = auth.broker.revoke(&offline_token).await
    {
        tracing::warn!(%error, "the offline token of a refused sign-in could not be revoked");
    }
    kept
}

async fn app_token(State(auth): State<Auth>, headers: HeaderMap) -> Result<Json<AppToken>, Error> {
    let session_token = bearer(&headers).ok_or(Error::Unauthorized)?;
    let broker = &auth.broker;
    let (user, ciphertext, nonce): (Uuid, Vec<u8>, Vec<u8>) = sqlx::query_as(
        "UPDATE app_sessions SET last_used_at = now(), expires_at = now() + $2 \
         FROM offline_tokens \
         WHERE app_sessions.token_hash = $1 AND app_sessions.expires_at > now() \
         AND offline_tokens.user_id = app_sessions.user_id \
         RETURNING app_sessions.user_id, offline_tokens.ciphertext, offline_tokens.nonce",
    )
    .bind(digest(session_token))
    .bind(broker.session_idle)
    .fetch_optional(&auth.pool)
    .await?
    .ok_or(Error::Unauthorized)?;
    let offline_token = broker
        .open(user, &ciphertext, &nonce)
        .ok_or(Error::Unauthorized)?;
    let app = broker
        .refresh(&offline_token, &broker.app_scope)
        .await
        .map_err(|error| error.refused_as(Error::Unauthorized))?;
    auth.keep(user, &ciphertext, app.refresh_token.as_deref())
        .await;
    Ok(Json(AppToken {
        access_token: app.access_token,
        expires_in: app.expires_in,
    }))
}

async fn sign_out(State(auth): State<Auth>, headers: HeaderMap) -> Result<StatusCode, Error> {
    let session_token = bearer(&headers).ok_or(Error::Unauthorized)?;
    sqlx::query("DELETE FROM app_sessions WHERE token_hash = $1")
        .bind(digest(session_token))
        .execute(&auth.pool)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn start_run(
    State(auth): State<Auth>,
    user: User,
    run: Result<Path<Uuid>, PathRejection>,
    request: Result<Json<StartRun>, JsonRejection>,
) -> Result<StatusCode, Error> {
    let Path(run) = run?;
    let Json(StartRun { agent }) = request?;
    let scope = auth
        .broker
        .runs
        .scopes
        .get(&agent)
        .ok_or(Error::NotFound)?
        .join(" ");
    let signed_in: bool =
        sqlx::query_scalar("SELECT EXISTS (SELECT 1 FROM offline_tokens WHERE user_id = $1)")
            .bind(user.id)
            .fetch_one(&auth.pool)
            .await?;
    if !signed_in {
        return Err(Error::SignInNeeded);
    }
    sqlx::query(
        "INSERT INTO runs (id, user_id, agent, scope) VALUES ($1, $2, $3, $4) \
         ON CONFLICT (id) DO NOTHING",
    )
    .bind(run)
    .bind(user.id)
    .bind(agent)
    .bind(scope)
    .execute(&auth.pool)
    .await?;
    let owner: Uuid = sqlx::query_scalar("SELECT user_id FROM runs WHERE id = $1")
        .bind(run)
        .fetch_one(&auth.pool)
        .await?;
    if owner == user.id {
        Ok(StatusCode::NO_CONTENT)
    } else {
        Err(Error::NotFound)
    }
}

async fn run_token(
    State(auth): State<Auth>,
    _: Harness,
    request: Result<Json<RunTokenRequest>, JsonRejection>,
) -> Result<Json<RunToken>, Error> {
    let Json(RunTokenRequest { run_id, user_id }) = request?;
    let broker = &auth.broker;
    let run: Run = sqlx::query_as(
        "SELECT runs.scope, \
         runs.ended_at IS NULL AND runs.created_at > now() - $3 AS active, \
         offline_tokens.ciphertext, offline_tokens.nonce \
         FROM runs LEFT JOIN offline_tokens USING (user_id) \
         WHERE runs.id = $1 AND runs.user_id = $2",
    )
    .bind(run_id)
    .bind(user_id)
    .bind(broker.runs.max_age)
    .fetch_optional(&auth.pool)
    .await?
    .ok_or(Error::NotFound)?;
    if !run.active {
        return Err(Error::RunEnded);
    }
    let (ciphertext, nonce) = run.ciphertext.zip(run.nonce).ok_or(Error::AccessEnded)?;
    let offline_token = broker
        .open(user_id, &ciphertext, &nonce)
        .ok_or(Error::AccessEnded)?;
    let token = broker
        .refresh(&offline_token, &format!("openid {}", run.scope))
        .await
        .map_err(|error| error.refused_as(Error::AccessEnded))?;
    auth.keep(user_id, &ciphertext, token.refresh_token.as_deref())
        .await;
    Ok(Json(RunToken {
        access_token: token.access_token,
        expires_in: token.expires_in,
        scope: run.scope,
    }))
}

async fn end_run(
    State(auth): State<Auth>,
    _: Harness,
    run: Result<Path<Uuid>, PathRejection>,
) -> Result<StatusCode, Error> {
    let Path(run) = run?;
    sqlx::query("UPDATE runs SET ended_at = now() WHERE id = $1 AND ended_at IS NULL")
        .bind(run)
        .execute(&auth.pool)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) fn router(auth: Auth) -> Router {
    Router::new()
        .route("/api/auth/session", post(sign_in))
        .route("/api/auth/token", post(app_token))
        .route("/api/auth/logout", post(sign_out))
        .route("/api/runs/{run_id}", put(start_run).delete(end_run))
        .route("/api/run-tokens", post(run_token))
        .with_state(auth)
}
