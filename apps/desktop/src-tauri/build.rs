use std::{env, path::Path};

fn main() -> Result<(), env::VarError> {
    for file in ["../.env", "../.env.example"] {
        if Path::new(file).exists() {
            println!("cargo::rerun-if-changed={file}");
            dotenvy::from_path(file).ok();
        }
    }
    for name in ["VITE_ZUMI_API_URL", "KEYCLOAK_URL"] {
        println!("cargo::rerun-if-env-changed={name}");
        println!("cargo::rustc-env={name}={}", env::var(name)?);
    }
    tauri_build::build();
    Ok(())
}
