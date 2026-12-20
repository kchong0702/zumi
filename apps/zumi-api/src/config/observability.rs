use reqwest::Url;
use serde::Deserialize;
use validator::Validate;

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LogFormat {
    Json,
    Text,
}

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Observability {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub service_name: String,
    pub log_level: String,
    pub log_format: LogFormat,
    pub tracing_enabled: bool,
    pub otlp_endpoint: Url,
}
