mod error;

use std::time::Duration;

use axum::body::Bytes;
use reqwest::{Response, StatusCode, Url, header::CONTENT_TYPE};
use rusty_s3::{Bucket, BucketError, Credentials, S3Action, UrlStyle};
use secrecy::ExposeSecret;

use crate::config;

pub(crate) use error::Error;

pub(crate) struct Storage {
    http: reqwest::Client,
    bucket: Bucket,
    credentials: Credentials,
    link_ttl: Duration,
    upload_timeout: Duration,
}

pub(crate) fn is_sha256(hash: &str) -> bool {
    hash.len() == 64 && hash.bytes().all(|byte| byte.is_ascii_hexdigit())
}

fn found(response: Response) -> Result<Option<Response>, Error> {
    match response.status() {
        status if status.is_success() => Ok(Some(response)),
        StatusCode::NOT_FOUND => Ok(None),
        status => Err(Error::Refused(status)),
    }
}

impl Storage {
    pub(crate) fn new(http: reqwest::Client, config: config::Sources) -> Result<Self, BucketError> {
        Ok(Self {
            http,
            bucket: Bucket::new(config.url, UrlStyle::Path, config.bucket, config.region)?,
            credentials: Credentials::new(
                config.access_key_id,
                config.secret_access_key.expose_secret(),
            ),
            link_ttl: config.link_ttl,
            upload_timeout: config.upload_timeout,
        })
    }

    pub(crate) async fn put(
        &self,
        key: &str,
        media_type: &str,
        content: Bytes,
    ) -> Result<(), Error> {
        let status = self
            .http
            .put(
                self.bucket
                    .put_object(Some(&self.credentials), key)
                    .sign(self.link_ttl),
            )
            .header(CONTENT_TYPE, media_type)
            .timeout(self.upload_timeout)
            .body(content)
            .send()
            .await?
            .status();

        if !status.is_success() {
            return Err(Error::Refused(status));
        }

        Ok(())
    }

    pub(crate) async fn delete(&self, key: &str) -> Result<(), Error> {
        let delete = self
            .bucket
            .delete_object(Some(&self.credentials), key)
            .sign(self.link_ttl);

        found(self.http.delete(delete).send().await?)?;

        Ok(())
    }

    fn signed(&self, key: &str) -> Url {
        self.bucket
            .get_object(Some(&self.credentials), key)
            .sign(self.link_ttl)
    }

    pub(crate) async fn get(&self, key: &str) -> Result<Option<Response>, Error> {
        found(
            self.http
                .get(self.signed(key))
                .timeout(self.upload_timeout)
                .send()
                .await?,
        )
    }

    pub(crate) async fn link(&self, key: &str) -> Result<Option<Url>, Error> {
        let head = self
            .bucket
            .head_object(Some(&self.credentials), key)
            .sign(self.link_ttl);

        Ok(found(self.http.head(head).send().await?)?.map(|_| self.signed(key)))
    }
}
