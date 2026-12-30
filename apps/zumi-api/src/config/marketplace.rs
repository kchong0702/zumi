use std::path::PathBuf;

use serde::Deserialize;
use validator::Validate;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Marketplace {
    pub catalog: PathBuf,
}
