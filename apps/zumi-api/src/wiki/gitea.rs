use axum::{
    body::Bytes,
    http::{HeaderValue, StatusCode, header::CONTENT_TYPE},
};
use base64::{
    Engine,
    prelude::{BASE64_STANDARD, BASE64_URL_SAFE_NO_PAD},
};
use percent_encoding::{AsciiSet, NON_ALPHANUMERIC, utf8_percent_encode};
use reqwest::{Method, RequestBuilder, Response};
use secrecy::{ExposeSecret, SecretString};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::json;
use time::OffsetDateTime;
use uuid::Uuid;

use crate::config;

use super::error::Error;

const PATH_SEGMENT: &AsciiSet = &NON_ALPHANUMERIC.remove(b'-').remove(b'_').remove(b'.');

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

#[derive(Deserialize)]
struct Entry {
    path: String,
    mode: String,
}

#[derive(Deserialize)]
struct Tree {
    tree: Vec<Entry>,
    truncated: bool,
}

#[derive(Deserialize)]
struct Contents {
    path: String,
    sha: String,
    content: Option<String>,
    #[serde(with = "time::serde::rfc3339")]
    last_committer_date: OffsetDateTime,
}

#[derive(Deserialize)]
struct CommittedFile {
    sha: String,
}

#[derive(Deserialize)]
struct Committed {
    content: CommittedFile,
}

#[derive(Serialize)]
pub(super) struct CodeFile {
    pub(super) path: String,
    pub(super) sha: String,
    pub(super) content: Option<String>,
}

pub(super) struct Page {
    pub(super) path: String,
    pub(super) content: String,
    pub(super) updated_at: OffsetDateTime,
}

pub(super) struct Gitea {
    http: reqwest::Client,
    url: String,
    username: String,
    password: SecretString,
}

fn encoded(path: &str) -> String {
    path.split('/')
        .map(|part| utf8_percent_encode(part, PATH_SEGMENT).to_string())
        .collect::<Vec<_>>()
        .join("/")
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

    pub(super) async fn files(&self, user: Uuid) -> Result<Vec<String>, Error> {
        let mut files = Vec::new();
        for page in 1.. {
            let request = self
                .request(Method::GET, &self.repo(user, "git/trees/main"))
                .query(&[("recursive", "true"), ("page", &page.to_string())]);

            let response = send(request, &[StatusCode::NOT_FOUND, StatusCode::BAD_REQUEST]).await?;

            if !response.status().is_success() {
                break;
            }

            let found: Tree = response.json().await?;

            files.extend(
                found
                    .tree
                    .into_iter()
                    .filter(|entry| {
                        entry.mode.starts_with("100")
                            && !entry.path.split('/').any(|part| part.starts_with('.'))
                    })
                    .map(|entry| entry.path),
            );

            if !found.truncated {
                break;
            }
        }

        Ok(files)
    }

    async fn contents(&self, user: Uuid, paths: &[String]) -> Result<Vec<Contents>, Error> {
        let mut contents = Vec::new();
        let mut left = paths;
        while !left.is_empty() {
            let request = self
                .request(Method::POST, &self.repo(user, "file-contents"))
                .query(&[("ref", "main")])
                .json(&json!({ "files": left }));

            let found: Vec<Option<Contents>> = send(request, &[]).await?.json().await?;

            if found.is_empty() {
                return Err(Error::NoFiles);
            }

            left = left.get(found.len()..).unwrap_or_default();
            contents.extend(found.into_iter().flatten());
        }

        Ok(contents)
    }

    pub(super) async fn pages(&self, user: Uuid, paths: &[String]) -> Result<Vec<Page>, Error> {
        self.contents(user, paths)
            .await?
            .into_iter()
            .map(|file| {
                let content = BASE64_STANDARD.decode(file.content.unwrap_or_default())?;

                Ok(Page {
                    path: file.path,
                    content: String::from_utf8_lossy(&content).into_owned(),
                    updated_at: file.last_committer_date,
                })
            })
            .collect()
    }

    pub(super) async fn code(&self, user: Uuid, paths: &[String]) -> Result<Vec<CodeFile>, Error> {
        self.contents(user, paths)
            .await?
            .into_iter()
            .map(|file| {
                let content = file
                    .content
                    .map(|content| BASE64_STANDARD.decode(content))
                    .transpose()?;

                Ok(CodeFile {
                    path: file.path,
                    sha: file.sha,
                    content: content.and_then(|content| String::from_utf8(content).ok()),
                })
            })
            .collect()
    }

    pub(super) async fn save(
        &self,
        user: Uuid,
        path: &str,
        content: &str,
        sha: &str,
    ) -> Result<String, Error> {
        let request = self
            .request(
                Method::PUT,
                &self.repo(user, &format!("contents/{}", encoded(path))),
            )
            .header("Sudo", user.to_string())
            .json(&json!({
                "branch": "main",
                "message": format!("Edit {path}"),
                "content": BASE64_STANDARD.encode(content),
                "sha": sha,
            }));

        let response = send(
            request,
            &[StatusCode::NOT_FOUND, StatusCode::UNPROCESSABLE_ENTITY],
        )
        .await?;

        match response.status() {
            StatusCode::NOT_FOUND => Err(Error::NotFound),
            StatusCode::UNPROCESSABLE_ENTITY => Err(Error::FileChanged),
            _ => Ok(response.json::<Committed>().await?.content.sha),
        }
    }

    pub(super) async fn file(&self, user: Uuid, path: &str) -> Result<(HeaderValue, Bytes), Error> {
        let request = self
            .request(
                Method::GET,
                &self.repo(user, &format!("media/{}", encoded(path))),
            )
            .query(&[("ref", "main")]);

        let response = send(request, &[]).await?;

        let media_type = response
            .headers()
            .get(CONTENT_TYPE)
            .cloned()
            .unwrap_or(HeaderValue::from_static("application/octet-stream"));

        Ok((media_type, response.bytes().await?))
    }
}
