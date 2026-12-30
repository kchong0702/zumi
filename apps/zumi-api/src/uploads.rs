mod domain;
mod error;
mod handlers;

pub(crate) use handlers::{read_upload, router};
