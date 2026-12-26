use axum::{
    Json,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
};
use keycloak_auth::User;
use serde::{Deserialize, Serialize};

use super::{Wiki, error::Error, gitea::CodeFile};

#[derive(Deserialize)]
pub(super) struct EditedFile {
    content: String,
    sha: String,
}

#[derive(Serialize)]
pub(super) struct SavedFile {
    sha: String,
}

pub(super) async fn files(
    State(wiki): State<Wiki>,
    user: User,
    name: Result<Path<String>, PathRejection>,
) -> Result<Json<Vec<CodeFile>>, Error> {
    let Path(name) = name?;
    let folder = format!("experiments/{name}/");

    let paths: Vec<String> = wiki
        .gitea
        .files(user.id)
        .await?
        .into_iter()
        .filter(|path| path.starts_with(&folder))
        .collect();

    if paths.is_empty() {
        return Err(Error::NotFound);
    }

    let files = wiki.gitea.code(user.id, &paths).await?;

    Ok(Json(
        files
            .into_iter()
            .map(|file| CodeFile {
                path: file.path[folder.len()..].to_owned(),
                ..file
            })
            .collect(),
    ))
}

pub(super) async fn save(
    State(wiki): State<Wiki>,
    user: User,
    path: Result<Path<(String, String)>, PathRejection>,
    edited: Result<Json<EditedFile>, JsonRejection>,
) -> Result<Json<SavedFile>, Error> {
    let Path((name, file)) = path?;
    let Json(edited) = edited?;
    let path = format!("experiments/{name}/{file}");

    if path
        .split('/')
        .any(|part| part.is_empty() || part.starts_with('.'))
    {
        return Err(Error::NotFound);
    }

    Ok(Json(SavedFile {
        sha: wiki
            .gitea
            .save(user.id, &path, &edited.content, &edited.sha)
            .await?,
    }))
}
