use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AccessToken {
    access_token: String,
    expires_in: u64,
}
