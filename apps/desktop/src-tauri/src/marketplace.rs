use std::sync::{Mutex, PoisonError};

use serde::Serialize;
use tauri::{AppHandle, State};
use url::Url;

use crate::authorization::{
    Authorization, AuthorizationError, Loopback, Redemption, focus_window, open_page,
};

/// The authorization whose consent page the webview is asking the Zumi API for.
#[derive(Default)]
pub struct Connecting(Mutex<Option<Authorization>>);

/// What the Zumi API needs to make a provider's consent page.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ConsentRequest {
    redirect_uri: String,
    code_challenge: String,
    state: String,
}

/// The consent page at `url`, refusing one that is not https.
pub fn consent_page(url: &str) -> Result<Url, AuthorizationError> {
    let page = Url::parse(url)?;

    if page.scheme() != "https" {
        return Err(AuthorizationError::NotHttps);
    }

    Ok(page)
}

/// Starts connecting an account, before its consent page is known.
#[expect(
    clippy::needless_pass_by_value,
    reason = "Tauri passes a command its state by value"
)]
#[tauri::command]
pub fn start_connection(
    loopback: State<'_, Loopback>,
    connecting: State<'_, Connecting>,
) -> Result<ConsentRequest, AuthorizationError> {
    let authorization = loopback.start("")?;

    let request = ConsentRequest {
        redirect_uri: authorization.redirect_uri().to_owned(),
        code_challenge: authorization.challenge().as_str().to_owned(),
        state: authorization.state().secret().clone(),
    };

    *connecting.0.lock().unwrap_or_else(PoisonError::into_inner) = Some(authorization);

    Ok(request)
}

/// Opens the consent page of the connection with this `state` and waits for its code.
#[tauri::command]
pub async fn finish_connection(
    app: AppHandle,
    loopback: State<'_, Loopback>,
    connecting: State<'_, Connecting>,
    state: String,
    url: String,
) -> Result<Redemption, AuthorizationError> {
    let authorization = connecting
        .0
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .take_if(|started| *started.state().secret() == state)
        .ok_or(AuthorizationError::Cancelled)?;

    let page = consent_page(&url).inspect_err(|_| loopback.cancel())?;
    open_page(&app, &page).inspect_err(|_| loopback.cancel())?;
    let redemption = loopback.finish(authorization).await?;
    focus_window(&app);

    Ok(redemption)
}

/// Stops connecting an account; with a `state`, only when that connection still waits for its
/// consent page.
#[expect(
    clippy::needless_pass_by_value,
    reason = "Tauri passes a command its state by value"
)]
#[tauri::command]
pub fn cancel_connection(
    loopback: State<'_, Loopback>,
    connecting: State<'_, Connecting>,
    state: Option<String>,
) {
    let cancelled = connecting
        .0
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .take_if(|started| {
            state
                .as_ref()
                .is_none_or(|state| started.state().secret() == state)
        });

    if state.is_none() || cancelled.is_some() {
        loopback.cancel();
    }
}
