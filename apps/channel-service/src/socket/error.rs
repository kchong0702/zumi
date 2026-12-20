use axum::{
    http::{StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
};

#[derive(Debug, thiserror::Error)]
pub(crate) enum Refused {
    #[error("invalid token")]
    Unauthorized,
    #[error("too many sockets are waiting to authenticate")]
    Busy,
    #[error("origin not allowed")]
    Origin,
}

impl IntoResponse for Refused {
    fn into_response(self) -> Response {
        let message = self.to_string();

        match self {
            Self::Unauthorized => (
                StatusCode::UNAUTHORIZED,
                [(WWW_AUTHENTICATE, "Bearer")],
                message,
            )
                .into_response(),
            Self::Busy => (StatusCode::SERVICE_UNAVAILABLE, message).into_response(),
            Self::Origin => (StatusCode::FORBIDDEN, message).into_response(),
        }
    }
}
