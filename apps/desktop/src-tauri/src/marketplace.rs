use std::sync::{Mutex, PoisonError};

use serde::Serialize;
use tauri::{AppHandle, State};
use url::Url;

use crate::authorization::{
    Authorization, AuthorizationError, Loopback, Redemption, focus_window, open_page,
};

#[derive(Default)]
pub struct Connecting(Mutex<Option<Authorization>>);

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ConsentRequest {
    redirect_uri: String,
    code_challenge: String,
    state: String,
}

pub fn consent_page(url: &str) -> Result<Url, AuthorizationError> {
    let page = Url::parse(url)?;

    if page.scheme() != "https" {
        return Err(AuthorizationError::NotHttps);
    }

    Ok(page)
}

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
