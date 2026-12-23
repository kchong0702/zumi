use serde::Deserialize;
use url::Url;
use validator::Validate;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub url: Url,
    pub public_url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub realm: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub client_id: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub client_secret: String,
}
