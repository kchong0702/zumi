use std::{collections::BTreeMap, time::Duration};

use serde::Deserialize;
use validator::Validate;

use super::validation::positive;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Runs {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub harness_client_id: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "positive"))]
    pub max_age: Duration,
    pub scopes: BTreeMap<String, Vec<String>>,
}
