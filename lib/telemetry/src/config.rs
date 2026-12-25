use serde::Deserialize;
use url::Url;
use validator::Validate;

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LogFormat {
    Json,
    Text,
}

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Config {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub service_name: String,
    pub log_level: String,
    pub log_format: LogFormat,
    pub tracing_enabled: bool,
    pub trace_level: String,
    pub metrics_enabled: bool,
    pub otlp_endpoint: Url,
}

impl Config {
    pub(crate) fn endpoint(&self, signal: &str) -> String {
        let base = self.otlp_endpoint.as_str().trim_end_matches('/');

        format!("{base}/v1/{signal}")
    }
}
