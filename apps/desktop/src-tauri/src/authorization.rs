mod error;

use std::{
    mem,
    sync::{Mutex, PoisonError},
    time::Duration,
};

use oauth2::{CsrfToken, PkceCodeChallenge, PkceCodeVerifier};
use serde::Serialize;
use tauri::{AppHandle, Manager};
use tauri_plugin_opener::OpenerExt;
use tokio::{sync::oneshot, time::timeout};
use url::Url;

pub use error::AuthorizationError;

const CALLBACK_TIMEOUT: Duration = Duration::from_mins(5);
const RETURN_PAGE: &str = include_str!("authorization/return_to_zumi.html");

/// What a server needs to redeem the code the browser came back with.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Redemption {
    pub code: String,
    pub code_verifier: String,
    pub redirect_uri: String,
}

/// One trip through the system browser, from its page to its callback.
pub struct Authorization {
    state: CsrfToken,
    challenge: PkceCodeChallenge,
    verifier: PkceCodeVerifier,
    redirect_uri: String,
    callback: oneshot::Receiver<String>,
}

impl Authorization {
    /// The state the callback has to bring back.
    #[must_use]
    pub fn state(&self) -> &CsrfToken {
        &self.state
    }

    /// The PKCE challenge for the page's address.
    #[must_use]
    pub fn challenge(&self) -> &PkceCodeChallenge {
        &self.challenge
    }

    /// The loopback address the browser comes back to.
    #[must_use]
    pub fn redirect_uri(&self) -> &str {
        &self.redirect_uri
    }

    fn redeem(self, callback: &str) -> Result<Redemption, AuthorizationError> {
        let callback = Url::parse(callback)?;

        let parameter = |name: &str| {
            callback
                .query_pairs()
                .find_map(|(key, value)| (key == name).then(|| value.into_owned()))
        };

        if parameter("state").as_ref() != Some(self.state.secret()) {
            return Err(AuthorizationError::WrongState);
        }

        if let Some(error) = parameter("error") {
            return Err(AuthorizationError::Refused(error));
        }

        Ok(Redemption {
            code: parameter("code").ok_or(AuthorizationError::NoCode)?,
            code_verifier: self.verifier.into_secret(),
            redirect_uri: self.redirect_uri,
        })
    }
}

/// Listens on 127.0.0.1 for the browser to come back, for one authorization at a time.
#[derive(Default)]
pub struct Loopback {
    listening_port: Mutex<Option<u16>>,
}

impl Loopback {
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

    /// Starts an authorization that comes back to `path`, and cancels the one that waits.
    pub fn start(&self, path: &str) -> Result<Authorization, AuthorizationError> {
        let (sender, callback) = oneshot::channel();
        let mut sender = Some(sender);

        let port = tauri_plugin_oauth::start_with_config(
            tauri_plugin_oauth::OauthConfig {
                response: Some(RETURN_PAGE.into()),
                ..Default::default()
            },
            move |url| {
                if let Some(sender) = sender.take() {
                    sender.send(url).ok();
                }
            },
        )?;

        self.listen_on(Some(port));

        let (challenge, verifier) = PkceCodeChallenge::new_random_sha256();

        Ok(Authorization {
            state: CsrfToken::new_random(),
            challenge,
            verifier,
            redirect_uri: format!("http://127.0.0.1:{port}{path}"),
            callback,
        })
    }

    /// Waits up to five minutes for the callback and takes its code, refusing one that this
    /// authorization did not start.
    pub async fn finish(
        &self,
        mut authorization: Authorization,
    ) -> Result<Redemption, AuthorizationError> {
        let Ok(callback) = timeout(CALLBACK_TIMEOUT, &mut authorization.callback).await else {
            self.listen_on(None);
            return Err(AuthorizationError::TimedOut);
        };

        authorization.redeem(&callback.map_err(|_| AuthorizationError::Cancelled)?)
    }

    /// Stops waiting for the browser.
    pub fn cancel(&self) {
        self.listen_on(None);
    }
}

pub(crate) fn open_page(app: &AppHandle, page: &Url) -> Result<(), AuthorizationError> {
    Ok(app.opener().open_url(page.as_str(), None::<&str>)?)
}

pub(crate) fn focus_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        window.set_focus().ok();
    }
}
