use oauth2::{CsrfToken, PkceCodeChallenge, PkceCodeVerifier};
use serde::Serialize;
use tokio::sync::oneshot;
use url::Url;

use super::AuthorizationError;

/// What a server needs to redeem the code the browser came back with.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Redemption {
    pub code: String,
    pub code_verifier: String,
    pub redirect_uri: String,
}

/// One trip through the system browser, from its page to its callback.
pub struct Authorization {
    pub(super) state: CsrfToken,
    pub(super) challenge: PkceCodeChallenge,
    pub(super) verifier: PkceCodeVerifier,
    pub(super) redirect_uri: String,
    pub(super) callback: oneshot::Receiver<String>,
}

impl Authorization {
    /// The state the callback has to bring back.
    #[must_use]
    pub fn state(&self) -> &CsrfToken {
        &self.state
    }

    /// The PKCE challenge for the page's address.
    #[must_use]
    pub fn challenge(&self) -> &PkceCodeChallenge {
        &self.challenge
    }

    /// The loopback address the browser comes back to.
    #[must_use]
    pub fn redirect_uri(&self) -> &str {
        &self.redirect_uri
    }

    pub(super) fn redeem(self, callback: &str) -> Result<Redemption, AuthorizationError> {
        let callback = Url::parse(callback)?;

        let parameter = |name: &str| {
            callback
                .query_pairs()
                .find_map(|(key, value)| (key == name).then(|| value.into_owned()))
        };

        if parameter("state").as_ref() != Some(self.state.secret()) {
            return Err(AuthorizationError::WrongState);
        }

        if let Some(error) = parameter("error") {
            return Err(AuthorizationError::Refused(error));
        }

        Ok(Redemption {
            code: parameter("code").ok_or(AuthorizationError::NoCode)?,
            code_verifier: self.verifier.into_secret(),
            redirect_uri: self.redirect_uri,
        })
    }
}
