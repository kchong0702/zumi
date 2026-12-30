use axum::http::StatusCode;
use base64::{Engine, prelude::BASE64_URL_SAFE_NO_PAD};
use reqwest::{Method, RequestBuilder, Response};
use secrecy::{ExposeSecret, SecretString};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::json;
use time::OffsetDateTime;
use uuid::Uuid;

use crate::config;

use super::error::Error;

#[derive(Deserialize)]
struct AccessToken {
    sha1: String,
}

#[derive(Deserialize)]
struct Account {
    login: String,
}

#[derive(Deserialize)]
struct ListedToken {
    name: String,
    #[serde(with = "time::serde::rfc3339")]
    created_at: OffsetDateTime,
}

pub(super) struct Gitea {
    http: reqwest::Client,
    url: String,
    username: String,
    password: SecretString,
}

async fn send(request: RequestBuilder, allowed: &[StatusCode]) -> Result<Response, Error> {
    let response = request.send().await?;
    let status = response.status();

    if status.is_success() || allowed.contains(&status) {
        Ok(response)
    } else {
        Err(Error::Refused(status))
    }
}

impl Gitea {
    pub(super) fn new(http: reqwest::Client, config: config::GiteaServer) -> Self {
        Self {
            http,
            url: config.url.as_str().trim_end_matches('/').to_owned(),
            username: config.username,
            password: config.password,
        }
    }

    pub(super) fn repo_url(&self, user: Uuid) -> String {
        format!("{}/{}/{user}.git", self.url, self.username)
    }

    fn request(&self, method: Method, path: &str) -> RequestBuilder {
        self.http
            .request(method, format!("{}/api/v1/{path}", self.url))
            .basic_auth(&self.username, Some(self.password.expose_secret()))
    }

    fn repo(&self, user: Uuid, path: &str) -> String {
        format!("repos/{}/{user}/{path}", self.username)
    }

    pub(super) async fn ensure_wiki(&self, user: Uuid) -> Result<(), Error> {
        let access = self.repo(user, &format!("collaborators/{user}"));
        let granted = send(self.request(Method::GET, &access), &[StatusCode::NOT_FOUND]).await?;

        if granted.status().is_success() {
            return Ok(());
        }

        send(
            self.request(Method::POST, "admin/users").json(&json!({
                "username": user,
                "email": format!("{user}@zumi.invalid"),
                "password": BASE64_URL_SAFE_NO_PAD.encode(rand::random::<[u8; 32]>()),
                "must_change_password": false,
                "restricted": true,
                "visibility": "private",
            })),
            &[StatusCode::CONFLICT],
        )
        .await?;

        send(
            self.request(Method::POST, "user/repos").json(&json!({
                "name": user,
                "private": true,
                "default_branch": "main",
            })),
            &[StatusCode::CONFLICT],
        )
        .await?;

        send(
            self.request(Method::PUT, &access)
                .json(&json!({ "permission": "write" })),
            &[],
        )
        .await?;

        Ok(())
    }

    pub(super) async fn create_token(&self, user: Uuid, name: Uuid) -> Result<String, Error> {
        let request = self
            .request(Method::POST, &format!("users/{user}/tokens"))
            .json(&json!({ "name": name, "scopes": ["write:repository"] }));

        let created: AccessToken = send(request, &[]).await?.json().await?;

        Ok(created.sha1)
    }

    async fn list<T: DeserializeOwned>(&self, path: &str) -> Result<Vec<T>, Error> {
        let mut items = Vec::new();
        for page in 1.. {
            let request = self.request(Method::GET, path).query(&[("page", page)]);
            let found: Vec<T> = send(request, &[]).await?.json().await?;

            if found.is_empty() {
                break;
            }

            items.extend(found);
        }

        Ok(items)
    }

    pub(super) async fn wiki_accounts(&self) -> Result<Vec<Uuid>, Error> {
        let accounts: Vec<Account> = self.list("admin/users").await?;

        Ok(accounts
            .iter()
            .filter_map(|account| Uuid::parse_str(&account.login).ok())
            .collect())
    }

    pub(super) async fn old_tokens(
        &self,
        user: Uuid,
        created_before: OffsetDateTime,
    ) -> Result<Vec<Uuid>, Error> {
        let tokens: Vec<ListedToken> = self.list(&format!("users/{user}/tokens")).await?;

        Ok(tokens
            .iter()
            .filter(|token| token.created_at < created_before)
            .filter_map(|token| Uuid::parse_str(&token.name).ok())
            .collect())
    }

    pub(super) async fn delete_token(&self, user: Uuid, name: Uuid) -> Result<(), Error> {
        send(
            self.request(Method::DELETE, &format!("users/{user}/tokens/{name}")),
            &[StatusCode::NOT_FOUND],
        )
        .await?;

        Ok(())
    }
}
