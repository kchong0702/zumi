mod error;
mod keychain;
mod session;

use oauth2::{AuthUrl, ClientId, RedirectUrl, Scope, basic::BasicClient};
use tauri::{AppHandle, State};
use url::Url;

use crate::authorization::{Authorization, Loopback, focus_window, open_page};

pub use error::AuthError;
pub use session::AccessToken;

const CLIENT_ID: &str = "zumi-app";
const SCOPES: [&str; 7] = [
    "openid",
    "offline_access",
    "app",
    "search",
    "browse",
    "schedule",
    "connections",
];

#[derive(Default)]
pub struct Auth {
    http: reqwest::Client,
}

pub fn sign_in_page(authorization: &Authorization) -> Result<Url, AuthError> {
    let (page, _) = BasicClient::new(ClientId::new(CLIENT_ID.to_owned()))
        .set_auth_uri(AuthUrl::new(format!(
            "{}/protocol/openid-connect/auth",
            env!("KEYCLOAK_URL")
        ))?)
        .set_redirect_uri(RedirectUrl::new(authorization.redirect_uri().to_owned())?)
        .authorize_url(|| authorization.state().clone())
        .add_scopes(SCOPES.map(|scope| Scope::new(scope.to_owned())))
        .set_pkce_challenge(authorization.challenge().clone())
        .url();

    Ok(page)
}

#[tauri::command]
pub async fn sign_in(
    app: AppHandle,
    auth: State<'_, Auth>,
    loopback: State<'_, Loopback>,
) -> Result<AccessToken, AuthError> {
    let authorization = loopback.start("/callback")?;
    open_page(&app, &sign_in_page(&authorization)?)?;
    let redemption = loopback.finish(authorization).await?;
    let access_token = session::open(&auth.http, &redemption).await?;
    focus_window(&app);

    Ok(access_token)
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "Tauri passes a command its state by value"
)]
#[tauri::command]
pub fn cancel_sign_in(loopback: State<'_, Loopback>) {
    loopback.cancel();
}

#[tauri::command]
pub async fn access_token(auth: State<'_, Auth>) -> Result<Option<AccessToken>, AuthError> {
    session::renew(&auth.http).await
}

#[tauri::command]
pub async fn sign_out(auth: State<'_, Auth>) -> Result<(), AuthError> {
    session::close(&auth.http).await
}
