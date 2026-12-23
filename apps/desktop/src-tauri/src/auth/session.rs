use std::time::Duration;

use reqwest::{Client, StatusCode};
use serde::{Deserialize, Serialize};

use super::{AuthError, authorization::Redemption, keychain};
use crate::API_URL;

const REQUEST_TIMEOUT: Duration = Duration::from_secs(15);

/// A token for the Zumi API and the socket, and the seconds it lasts.
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AccessToken {
    access_token: String,
    expires_in: u64,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct OpenedSession {
    session_token: String,
    #[serde(flatten)]
    access_token: AccessToken,
}

pub(super) async fn open(http: &Client, redemption: &Redemption) -> Result<AccessToken, AuthError> {
    let session: OpenedSession = http
        .post(format!("{API_URL}/api/auth/session"))
        .json(redemption)
        .timeout(REQUEST_TIMEOUT)
        .send()
        .await?
        .error_for_status()?
        .json()
        .await?;

    keychain::store(&session.session_token)?;

    Ok(session.access_token)
}

pub(super) async fn renew(http: &Client) -> Result<Option<AccessToken>, AuthError> {
    let Some(session_token) = keychain::load()? else {
        return Ok(None);
    };

    let response = http
        .post(format!("{API_URL}/api/auth/token"))
        .bearer_auth(session_token)
        .timeout(REQUEST_TIMEOUT)
        .send()
        .await?;

    if response.status() == StatusCode::UNAUTHORIZED {
        keychain::delete()?;
        return Ok(None);
    }

    Ok(Some(response.error_for_status()?.json().await?))
}

pub(super) async fn close(http: &Client) -> Result<(), AuthError> {
    let Some(session_token) = keychain::load()? else {
        return Ok(());
    };

    let response = http
        .post(format!("{API_URL}/api/auth/logout"))
        .bearer_auth(session_token)
        .timeout(REQUEST_TIMEOUT)
        .send()
        .await?;

    if response.status() != StatusCode::UNAUTHORIZED {
        response.error_for_status()?;
    }

    Ok(keychain::delete()?)
}
