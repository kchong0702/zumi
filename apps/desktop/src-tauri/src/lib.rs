pub mod auth;
pub mod authorization;
pub mod marketplace;

use auth::Auth;
use authorization::Loopback;
use marketplace::Connecting;
use tauri::{Manager, ipc::CapabilityBuilder};

const API_URL: &str = env!("VITE_ZUMI_API_URL");

pub fn run() -> tauri::Result<()> {
    tracing_subscriber::fmt().init();

    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_http::init())
        .manage(Auth::default())
        .manage(Loopback::default())
        .manage(Connecting::default())
        .setup(|app| {
            app.add_capability(
                CapabilityBuilder::new("zumi-api")
                    .window("main")
                    .permission_scoped(
                        "http:default",
                        vec![format!("{API_URL}/*")],
                        Vec::<String>::new(),
                    ),
            )?;

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            auth::sign_in,
            auth::cancel_sign_in,
            auth::access_token,
            auth::sign_out,
            marketplace::start_connection,
            marketplace::finish_connection,
            marketplace::cancel_connection,
        ])
        .run(tauri::generate_context!())
}
