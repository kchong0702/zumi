mod authorization;
mod error;
mod keychain;
mod session;

use std::{
    mem,
    sync::{Mutex, PoisonError},
    time::Duration,
};

use tauri::{AppHandle, Manager, State};
use tauri_plugin_opener::OpenerExt;
use tokio::{sync::oneshot, time::timeout};

pub use authorization::Authorization;
pub use error::AuthError;
pub use session::AccessToken;

const SIGN_IN_TIMEOUT: Duration = Duration::from_mins(5);
const SIGNED_IN_PAGE: &str = include_str!("auth/signed_in.html");

/// Signs the user in and keeps their session between runs of the app.
#[derive(Default)]
pub struct Auth {
    http: reqwest::Client,
    listening_port: Mutex<Option<u16>>,
}

impl Auth {
    fn listen_on(&self, port: Option<u16>) {
        let previous = mem::replace(
            &mut *self
                .listening_port
                .lock()
                .unwrap_or_else(PoisonError::into_inner),
            port,
        );

        if let Some(previous) = previous {
            tauri_plugin_oauth::cancel(previous).ok();
        }
    }
}

/// Signs in through the system browser and stores the session in the OS keychain.
#[tauri::command]
pub async fn sign_in(app: AppHandle, auth: State<'_, Auth>) -> Result<AccessToken, AuthError> {
    let (sender, callback) = oneshot::channel();
    let mut sender = Some(sender);

    let port = tauri_plugin_oauth::start_with_config(
        tauri_plugin_oauth::OauthConfig {
            response: Some(SIGNED_IN_PAGE.into()),
            ..Default::default()
        },
        move |url| {
            if let Some(sender) = sender.take() {
                sender.send(url).ok();
            }
        },
    )?;

    auth.listen_on(Some(port));

    let authorization = Authorization::new(port)?;

    app.opener()
        .open_url(authorization.url().as_str(), None::<&str>)?;

    let Ok(callback) = timeout(SIGN_IN_TIMEOUT, callback).await else {
        auth.listen_on(None);
        return Err(AuthError::TimedOut);
    };

    let redemption = authorization.redeem(&callback.map_err(|_| AuthError::Cancelled)?)?;

    let access_token = session::open(&auth.http, &redemption).await?;

    if let Some(window) = app.get_webview_window("main") {
        window.set_focus().ok();
    }

    Ok(access_token)
}

/// Stops waiting for the browser.
#[expect(
    clippy::needless_pass_by_value,
    reason = "Tauri passes a command its state by value"
)]
#[tauri::command]
pub fn cancel_sign_in(auth: State<'_, Auth>) {
    auth.listen_on(None);
}

/// Gets a new access token, or `None` when the user has to sign in.
#[tauri::command]
pub async fn access_token(auth: State<'_, Auth>) -> Result<Option<AccessToken>, AuthError> {
    session::renew(&auth.http).await
}

/// Ends the session on the server and removes it from the OS keychain.
#[tauri::command]
pub async fn sign_out(auth: State<'_, Auth>) -> Result<(), AuthError> {
    session::close(&auth.http).await
}
