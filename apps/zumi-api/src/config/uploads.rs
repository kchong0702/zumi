use serde::Deserialize;
use validator::Validate;

#[derive(Clone, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Uploads {
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_bytes: usize,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_picture_bytes: usize,
}
