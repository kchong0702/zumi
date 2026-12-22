use axum::http::StatusCode;
use serde::Deserialize;

#[derive(Debug, thiserror::Error)]
pub enum ExchangeError {
    #[error("Keycloak refused the exchange with {status}: {body}")]
    Refused { status: StatusCode, body: String },
    #[error("the exchange request failed")]
    Http(#[from] reqwest::Error),
}

impl ExchangeError {
    #[must_use]
    pub fn token_invalid(&self) -> bool {
        #[derive(Deserialize)]
        struct Refusal<'a> {
            error: &'a str,
            error_description: Option<&'a str>,
        }

        let Self::Refused {
            status: StatusCode::BAD_REQUEST,
            body,
        } = self
        else {
            return false;
        };
        serde_json::from_str::<Refusal>(body).is_ok_and(|refusal| {
            refusal.error == "invalid_request" && refusal.error_description == Some("Invalid token")
        })
    }
}
