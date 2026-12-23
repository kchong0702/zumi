use tauri::{AppHandle, State};

use super::{AccessToken, Auth, AuthError};

#[tauri::command]
pub async fn sign_in(app: AppHandle, auth: State<'_, Auth>) -> Result<AccessToken, AuthError> {
    auth.sign_in(&app).await
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "Tauri passes a command its state by value"
)]
#[tauri::command]
pub fn cancel_sign_in(auth: State<'_, Auth>) {
    auth.cancel_sign_in();
}

#[tauri::command]
pub async fn access_token(auth: State<'_, Auth>) -> Result<Option<AccessToken>, AuthError> {
    auth.access_token().await
}

#[tauri::command]
pub async fn sign_out(auth: State<'_, Auth>) -> Result<(), AuthError> {
    auth.sign_out().await
}
