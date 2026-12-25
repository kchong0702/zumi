use std::time::Duration;

use base64::{Engine, prelude::BASE64_STANDARD};
use secrecy::SecretString;
use serde::{Deserialize, Deserializer, de};
use validator::Validate;

use super::validation::{deserialize_non_empty_secret, validate_positive};

pub struct OfflineTokenEncryptionKey(pub [u8; 32]);

impl<'de> Deserialize<'de> for OfflineTokenEncryptionKey {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let encoded = String::deserialize(deserializer)?;
        BASE64_STANDARD
            .decode(encoded)
            .ok()
            .and_then(|key| key.try_into().ok())
            .map(Self)
            .ok_or_else(|| de::Error::custom("must be 32 bytes in standard base64"))
    }
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct SignIn {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub client_id: String,
    #[serde(deserialize_with = "deserialize_non_empty_secret")]
    pub client_secret: SecretString,
    pub offline_token_encryption_key: OfflineTokenEncryptionKey,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub app_scope: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub session_idle: Duration,
}
