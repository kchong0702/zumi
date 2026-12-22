use std::{
    mem,
    sync::{Mutex, PoisonError},
    time::Duration,
};

use tauri::{AppHandle, Manager};
use tauri_plugin_opener::OpenerExt;
use tokio::{sync::oneshot, time::timeout};

use super::{AccessToken, AuthError, Authorization, zumi_api};

const SIGN_IN_TIMEOUT: Duration = Duration::from_mins(5);
const SIGNED_IN_PAGE: &str = include_str!("signed_in.html");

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

    pub(super) async fn sign_in(&self, app: &AppHandle) -> Result<AccessToken, AuthError> {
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

        self.listen_on(Some(port));

        let authorization = Authorization::new(port)?;

        app.opener()
            .open_url(authorization.url().as_str(), None::<&str>)?;

        let Ok(callback) = timeout(SIGN_IN_TIMEOUT, callback).await else {
            self.listen_on(None);
            return Err(AuthError::TimedOut);
        };

        let redemption = authorization.redeem(&callback.map_err(|_| AuthError::Cancelled)?)?;

        let access_token = zumi_api::open(&self.http, &redemption).await?;

        if let Some(window) = app.get_webview_window("main") {
            window.set_focus().ok();
        }

        Ok(access_token)
    }

    pub(super) fn cancel_sign_in(&self) {
        self.listen_on(None);
    }

    pub(super) async fn access_token(&self) -> Result<Option<AccessToken>, AuthError> {
        zumi_api::renew(&self.http).await
    }

    pub(super) async fn sign_out(&self) -> Result<(), AuthError> {
        zumi_api::close(&self.http).await
    }
}
