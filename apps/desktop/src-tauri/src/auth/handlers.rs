use tauri::{AppHandle, State};

use super::{AccessToken, Auth, AuthError};

/// Signs in through the system browser and stores the session in the OS keychain.
#[tauri::command]
pub async fn sign_in(app: AppHandle, auth: State<'_, Auth>) -> Result<AccessToken, AuthError> {
    auth.sign_in(&app).await
}

/// Stops waiting for the browser.
#[expect(
    clippy::needless_pass_by_value,
    reason = "Tauri passes a command its state by value"
)]
#[tauri::command]
pub fn cancel_sign_in(auth: State<'_, Auth>) {
    auth.cancel_sign_in();
}

/// Gets a new access token, or `None` when the user has to sign in.
#[tauri::command]
pub async fn access_token(auth: State<'_, Auth>) -> Result<Option<AccessToken>, AuthError> {
    auth.access_token().await
}

/// Ends the session on the server and removes it from the OS keychain.
#[tauri::command]
pub async fn sign_out(auth: State<'_, Auth>) -> Result<(), AuthError> {
    auth.sign_out().await
}
