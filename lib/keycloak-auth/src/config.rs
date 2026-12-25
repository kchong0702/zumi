use secrecy::{ExposeSecret, SecretString};
use serde::{Deserialize, Deserializer, de};
use url::Url;
use validator::Validate;

fn deserialize_non_empty_secret<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<SecretString, D::Error> {
    let secret = SecretString::deserialize(deserializer)?;

    if secret.expose_secret().trim().is_empty() {
        return Err(de::Error::custom("must not be empty"));
    }

    Ok(secret)
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub url: Url,
    pub public_url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub realm: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub client_id: String,
    #[serde(deserialize_with = "deserialize_non_empty_secret")]
    pub client_secret: SecretString,
}
