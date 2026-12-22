use oauth2::{
    AuthUrl, ClientId, CsrfToken, PkceCodeChallenge, PkceCodeVerifier, RedirectUrl, Scope,
    basic::BasicClient,
};
use serde::{Deserialize, Serialize};
use url::Url;

use super::AuthError;

const CLIENT_ID: &str = "zumi-app";
const SCOPES: [&str; 5] = ["openid", "offline_access", "app", "search", "browse"];

/// A token for the Zumi API and the socket, and the seconds it lasts.
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AccessToken {
    access_token: String,
    expires_in: u64,
}

/// What the Zumi API needs to open a session.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Redemption {
    pub code: String,
    pub code_verifier: String,
    pub redirect_uri: String,
}

/// One sign-in through the system browser, from its page to its callback.
pub struct Authorization {
    url: Url,
    state: CsrfToken,
    verifier: PkceCodeVerifier,
    redirect_uri: String,
}

impl Authorization {
    /// Starts a sign-in whose callback comes to `port` on 127.0.0.1.
    pub fn new(port: u16) -> Result<Self, AuthError> {
        let redirect_uri = format!("http://127.0.0.1:{port}/callback");
        let (challenge, verifier) = PkceCodeChallenge::new_random_sha256();

        let (url, state) = BasicClient::new(ClientId::new(CLIENT_ID.to_owned()))
            .set_auth_uri(AuthUrl::new(format!(
                "{}/protocol/openid-connect/auth",
                env!("KEYCLOAK_URL")
            ))?)
            .set_redirect_uri(RedirectUrl::new(redirect_uri.clone())?)
            .authorize_url(CsrfToken::new_random)
            .add_scopes(SCOPES.map(|scope| Scope::new(scope.to_owned())))
            .set_pkce_challenge(challenge)
            .url();

        Ok(Self {
            url,
            state,
            verifier,
            redirect_uri,
        })
    }

    /// The page the browser opens.
    #[must_use]
    pub fn url(&self) -> &Url {
        &self.url
    }

    /// Takes the code from the callback, refusing one that this sign-in did not start.
    pub fn redeem(self, callback: &str) -> Result<Redemption, AuthError> {
        let callback = Url::parse(callback)?;

        let parameter = |name: &str| {
            callback
                .query_pairs()
                .find_map(|(key, value)| (key == name).then(|| value.into_owned()))
        };

        if parameter("state").as_ref() != Some(self.state.secret()) {
            return Err(AuthError::WrongState);
        }

        if let Some(error) = parameter("error") {
            return Err(AuthError::Refused(error));
        }

        Ok(Redemption {
            code: parameter("code").ok_or(AuthError::NoCode)?,
            code_verifier: self.verifier.into_secret(),
            redirect_uri: self.redirect_uri,
        })
    }
}
