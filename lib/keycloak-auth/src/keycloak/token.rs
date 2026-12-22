use secrecy::{ExposeSecret, SecretString};

#[derive(Debug, Clone)]
pub struct AccessToken(pub(crate) SecretString);

impl AccessToken {
    #[must_use]
    pub fn as_str(&self) -> &str {
        self.0.expose_secret()
    }
}
