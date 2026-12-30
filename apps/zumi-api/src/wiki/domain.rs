use serde::Serialize;

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct WikiToken {
    pub(crate) repo_url: String,
    pub(crate) access_token: String,
    pub(crate) expires_in: u64,
}
