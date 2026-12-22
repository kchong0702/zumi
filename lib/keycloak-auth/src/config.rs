use serde::Deserialize;
use url::Url;

#[derive(Deserialize)]
pub struct Config {
    pub url: Url,
    pub public_url: Url,
    pub realm: String,
    pub client_id: String,
    pub client_secret: String,
}
