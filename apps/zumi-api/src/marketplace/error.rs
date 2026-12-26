use std::io;

use axum::{
    Json,
    extract::rejection::{JsonRejection, PathRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use rmcp::{ErrorData, model::SkillValidationError};
use serde::Serialize;
use serde_json::json;

use crate::connections;

#[derive(Debug, thiserror::Error)]
pub enum SkillError {
    #[error("its files could not be read: {0}")]
    Read(#[from] io::Error),
    #[error("it has no SKILL.md that starts with front matter between --- lines")]
    NoFrontmatter,
    #[error("its front matter is invalid: {0}")]
    Frontmatter(#[from] yaml_serde::Error),
    #[error("{0}")]
    Invalid(#[from] SkillValidationError),
}

#[derive(Debug, thiserror::Error)]
pub enum Problem {
    #[error("another item has the same id")]
    Repeated,
    #[error("{0} is empty")]
    Empty(&'static str),
    #[error("a skill has no server")]
    SkillServer,
    #[error("an MCP server needs its server, and has no instruction, digest or built_in")]
    NotAServer,
    #[error("its server's address must start with https://")]
    ServerUrl,
    #[error("there is no provider {0}")]
    Provider(String),
    #[error("another item has a tool named {0}")]
    Tool(String),
    #[error("Zumi has a tool named {0}")]
    OwnTool(String),
    #[error("a skill needs an instruction")]
    NoInstruction,
    #[error("a built-in has no digest, since its files aren't served")]
    BuiltInDigest,
    #[error("a skill that can be installed needs the digest of its files, {0}")]
    NoDigest(String),
    #[error("its files have the digest {0}, not the one the catalog pins")]
    Digest(String),
    #[error("{0}")]
    Skill(#[from] SkillError),
}

#[derive(Debug, thiserror::Error)]
pub enum CatalogError {
    #[error("the catalog could not be read: {0}")]
    Read(#[from] io::Error),
    #[error("the catalog is malformed: {0}")]
    Malformed(#[from] yaml_serde::Error),
    #[error("the catalog's item {id} is invalid: {problem}")]
    Item { id: String, problem: Problem },
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    InvalidRequest,
    NotFound,
    ItemChanged,
    BuiltIn,
    NotSetUp,
    OtherAccount,
    AccessNotGranted,
    ProviderUnavailable,
    MarketplaceUnavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
            Self::NotFound => "There is no such item.",
            Self::ItemChanged => "This item has a newer version. Look at it again first.",
            Self::BuiltIn => "This is part of Zumi and is always on.",
            Self::NotSetUp => "This Zumi isn't set up to connect these accounts yet.",
            Self::OtherAccount => {
                "Another item uses a different account. Choose that account, or disconnect it first."
            }
            Self::AccessNotGranted => {
                "Zumi didn't get all the access it asked for. Connect again and leave every box ticked."
            }
            Self::ProviderUnavailable => "The account's provider didn't answer. Try again.",
            Self::MarketplaceUnavailable => "Skills & MCP is unavailable right now. Try again.",
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the request is invalid")]
    Invalid,
    #[error("there is no such item")]
    NotFound,
    #[error("the item's version moved since the app read it")]
    Changed,
    #[error("the item is built in")]
    BuiltIn,
    #[error("another item uses a different account")]
    OtherAccount,
    #[error("{0}")]
    Connection(#[from] connections::Error),
    #[error("the database failed: {0}")]
    Database(#[from] sqlx::Error),
}

impl From<JsonRejection> for Error {
    fn from(_: JsonRejection) -> Self {
        Self::Invalid
    }
}

impl From<PathRejection> for Error {
    fn from(_: PathRejection) -> Self {
        Self::NotFound
    }
}

impl From<Error> for ErrorData {
    fn from(error: Error) -> Self {
        tracing::warn!(%error, "the user's skills could not be served");

        Self::internal_error("The user's skills are unavailable. Try again.", None)
    }
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::Changed => (StatusCode::CONFLICT, ErrorCode::ItemChanged),
            Self::BuiltIn => (StatusCode::CONFLICT, ErrorCode::BuiltIn),
            Self::OtherAccount => (StatusCode::CONFLICT, ErrorCode::OtherAccount),
            Self::Connection(connections::Error::NotSetUp) => {
                (StatusCode::CONFLICT, ErrorCode::NotSetUp)
            }
            Self::Connection(
                connections::Error::NotGranted | connections::Error::ReconnectNeeded,
            ) => (
                StatusCode::UNPROCESSABLE_ENTITY,
                ErrorCode::AccessNotGranted,
            ),
            Self::Connection(connections::Error::Provider(_)) => {
                tracing::warn!(error = %self, "a provider could not connect an account");
                (StatusCode::BAD_GATEWAY, ErrorCode::ProviderUnavailable)
            }
            Self::Connection(_) | Self::Database(_) => {
                tracing::warn!(error = %self, "the marketplace is unavailable");

                (
                    StatusCode::SERVICE_UNAVAILABLE,
                    ErrorCode::MarketplaceUnavailable,
                )
            }
        };

        (
            status,
            Json(json!({ "code": code, "message": code.message() })),
        )
            .into_response()
    }
}
