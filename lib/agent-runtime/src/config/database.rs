use std::time::Duration;

use secrecy::SecretString;
use serde::Deserialize;
use validator::{Validate, ValidationError};

use super::validation::{deserialize_non_empty_secret, validate_positive};

const MAX_SCHEMA_NAME_BYTES: usize = 51;

fn validate_schema_name(name: &str) -> Result<(), ValidationError> {
    let starts_well = name.starts_with(|c: char| c.is_ascii_lowercase() || c == '_');
    let plain = name
        .chars()
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_');

    if !starts_well || !plain || name.len() > MAX_SCHEMA_NAME_BYTES {
        return Err(ValidationError::new("schema_name").with_message(
            format!(
                "must be lowercase letters, digits and _, start with a letter or _, \
                 and be at most {MAX_SCHEMA_NAME_BYTES} bytes"
            )
            .into(),
        ));
    }

    Ok(())
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Database {
    #[serde(deserialize_with = "deserialize_non_empty_secret")]
    pub url: SecretString,
    #[validate(custom(function = "validate_schema_name"))]
    pub schema_name: String,
    #[validate(range(min = 2))]
    pub max_connections: u32,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub acquire_timeout: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub statement_timeout: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub keepalive_idle: Duration,
}
