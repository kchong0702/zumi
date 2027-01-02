use serde::Deserialize;
use validator::Validate;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Preferences {
    #[validate(range(exclusive_min = 0.0, message = "must be positive"))]
    pub default_daily_limit: f64,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub channel_client_id: String,
}
