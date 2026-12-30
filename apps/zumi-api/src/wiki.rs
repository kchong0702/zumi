mod domain;
mod error;
mod gitea;
mod handlers;
mod service;

pub(crate) use handlers::router;
pub(crate) use service::Wiki;
pub use service::delete_old_wiki_tokens;
