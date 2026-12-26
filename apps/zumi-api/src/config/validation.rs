use std::{fmt::Display, str::FromStr, time::Duration};

use secrecy::{ExposeSecret, SecretString};
use serde::{Deserialize, Deserializer, de};
use validator::ValidationError;

pub(super) fn validate_positive(duration: &Duration) -> Result<(), ValidationError> {
    if duration.is_zero() {
        return Err(
            ValidationError::new("positive").with_message("must be longer than zero".into())
        );
    }

    Ok(())
}

pub(super) fn deserialize_non_empty_secret<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<SecretString, D::Error> {
    let secret = SecretString::deserialize(deserializer)?;

    if secret.expose_secret().trim().is_empty() {
        return Err(de::Error::custom("must not be empty"));
    }

    Ok(secret)
}

pub(super) fn deserialize_optional<'de, D: Deserializer<'de>, T: FromStr<Err: Display>>(
    deserializer: D,
) -> Result<Option<T>, D::Error> {
    let text = String::deserialize(deserializer)?;

    if text.trim().is_empty() {
        return Ok(None);
    }

    text.parse().map(Some).map_err(de::Error::custom)
}
