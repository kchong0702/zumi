use std::{sync::Arc, time::Duration};

use rusty_s3::{Bucket, BucketError, Credentials, UrlStyle};
use secrecy::ExposeSecret;

use crate::{auth::Auth, config};

pub(super) struct Store {
    pub(super) http: reqwest::Client,
    pub(super) bucket: Bucket,
    pub(super) credentials: Credentials,
    pub(super) link_ttl: Duration,
    pub(super) upload_timeout: Duration,
}

#[derive(Clone)]
pub(crate) struct Sources {
    pub(super) auth: Arc<Auth>,
    pub(super) store: Arc<Store>,
}

impl Sources {
    pub(crate) fn new(
        auth: Arc<Auth>,
        http: reqwest::Client,
        config: config::Sources,
    ) -> Result<Self, BucketError> {
        Ok(Self {
            auth,
            store: Arc::new(Store {
                http,
                bucket: Bucket::new(config.url, UrlStyle::Path, config.bucket, config.region)?,
                credentials: Credentials::new(
                    config.access_key_id,
                    config.secret_access_key.expose_secret(),
                ),
                link_ttl: config.link_ttl,
                upload_timeout: config.upload_timeout,
            }),
        })
    }
}
