use std::{
    path::{Path, PathBuf},
    time::Duration,
};

use serde::Deserialize;
use validator::{Validate, ValidationError};

use super::validation::validate_positive;

const MAX_SOCKET_PATH_BYTES: usize = 100;

fn validate_socket(socket: &Path) -> Result<(), ValidationError> {
    if !socket.is_absolute() || socket.as_os_str().len() > MAX_SOCKET_PATH_BYTES {
        return Err(ValidationError::new("socket").with_message(
            format!("must be an absolute path of at most {MAX_SOCKET_PATH_BYTES} bytes").into(),
        ));
    }

    Ok(())
}

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Environment {
    Dev,
    Staging,
    Prod,
}

impl Environment {
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Dev => "dev",
            Self::Staging => "staging",
            Self::Prod => "prod",
        }
    }
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Server {
    pub env: Environment,
    #[validate(custom(function = "validate_socket"))]
    pub socket: PathBuf,
    pub exit_with_parent: bool,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub shutdown_timeout: Duration,
    #[validate(range(min = 1))]
    pub max_message_size: usize,
}
