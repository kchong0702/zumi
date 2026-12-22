pub mod auth;

use auth::Auth;

const API_URL: &str = env!("VITE_ZUMI_API_URL");

/// Opens the app and runs it until its window closes.
pub fn run() -> tauri::Result<()> {
    tracing_subscriber::fmt().init();

    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .manage(Auth::default())
        .invoke_handler(tauri::generate_handler![
            auth::sign_in,
            auth::cancel_sign_in,
            auth::access_token,
            auth::sign_out,
        ])
        .run(tauri::generate_context!())
}
