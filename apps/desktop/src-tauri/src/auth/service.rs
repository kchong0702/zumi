use super::{AccessToken, AuthError, zumi_api};
use crate::authorization::Redemption;

#[derive(Default)]
pub struct Auth {
    http: reqwest::Client,
}

impl Auth {
    pub(super) async fn sign_in(&self, redemption: &Redemption) -> Result<AccessToken, AuthError> {
        zumi_api::open(&self.http, redemption).await
    }

    pub(super) async fn access_token(&self) -> Result<Option<AccessToken>, AuthError> {
        zumi_api::renew(&self.http).await
    }

    pub(super) async fn sign_out(&self) -> Result<(), AuthError> {
        zumi_api::close(&self.http).await
    }
}
