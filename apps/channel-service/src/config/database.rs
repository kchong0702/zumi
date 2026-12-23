use serde::Deserialize;
use validator::Validate;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Database {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub url: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub schema_name: String,
}
