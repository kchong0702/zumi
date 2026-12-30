use std::collections::HashMap;

use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::header::{CONTENT_SECURITY_POLICY, CONTENT_TYPE, HeaderValue, X_CONTENT_TYPE_OPTIONS},
    response::{IntoResponse, Response},
    routing::{get, post, put},
};
use keycloak_auth::User;
use reqwest::Method;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::{auth::Harness, clients::harness, state::AppState};

use super::{
    domain::{
        CITATION, CodeFile, EMBED, ListedNote, Note, Source, Visual, WikiToken, citation, cited,
        is_note, listed, unique, visual,
    },
    error::Error,
    service::Wiki,
};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct WikiTokenRequest {
    run_id: Uuid,
    user_id: Uuid,
}

#[derive(Deserialize)]
struct EditedFile {
    content: String,
    sha: String,
}

#[derive(Serialize)]
struct SavedFile {
    sha: String,
}

async fn wiki_token(
    State(wiki): State<Wiki>,
    _: Harness,
    request: Result<Json<WikiTokenRequest>, JsonRejection>,
) -> Result<Json<WikiToken>, Error> {
    let Json(WikiTokenRequest { run_id, user_id }) = request?;

    Ok(Json(wiki.issue_token(run_id, user_id).await?))
}

async fn notes(State(wiki): State<Wiki>, user: User) -> Result<Json<Vec<ListedNote>>, Error> {
    let paths: Vec<String> = wiki
        .gitea
        .files(user.id)
        .await?
        .into_iter()
        .filter(|path| is_note(path))
        .collect();

    let pages = wiki.gitea.pages(user.id, &paths).await?;
    let mut notes: Vec<ListedNote> = pages.iter().map(listed).collect();
    notes.sort_by_key(|note| std::cmp::Reverse(note.updated_at));

    Ok(Json(notes))
}

async fn note(
    State(wiki): State<Wiki>,
    user: User,
    path: Result<Path<String>, PathRejection>,
) -> Result<Json<Note>, Error> {
    let Path(path) = path?;
    let files = wiki.gitea.files(user.id).await?;

    if !is_note(&path) || !files.contains(&path) {
        return Err(Error::NotFound);
    }

    let page = wiki
        .gitea
        .pages(user.id, &[path])
        .await?
        .pop()
        .ok_or(Error::NotFound)?;

    let mut ids = cited(&page.content);

    let snapshot_paths: Vec<String> = ids
        .iter()
        .map(|id| format!("sources/{id}.md"))
        .filter(|path| files.contains(path))
        .collect();

    let snapshots: HashMap<String, String> = wiki
        .gitea
        .pages(user.id, &snapshot_paths)
        .await?
        .into_iter()
        .map(|snapshot| {
            let id = snapshot.path["sources/".len()..].trim_end_matches(".md");
            (id.to_owned(), snapshot.content)
        })
        .collect();

    let visuals: Vec<Visual> = unique(
        EMBED
            .captures_iter(&page.content)
            .map(|found| found[1].trim().to_owned()),
    )
    .iter()
    .filter_map(|target| visual(target, &files))
    .collect();

    ids.extend(visuals.iter().filter_map(|visual| visual.source_id.clone()));

    let mut sources: Vec<Source> = if ids.is_empty() {
        Vec::new()
    } else {
        let query: Vec<(&str, &String)> = ids.iter().map(|id| ("id", id)).collect();
        let request = wiki.harness.request(Method::GET, "sources").query(&query);

        wiki.harness
            .send(&user, request)
            .await
            .map_err(harness::Error::loading_note_sources)?
    };

    sources.sort_by_key(|source| ids.iter().position(|id| *id == source.id));

    let citations = unique(
        CITATION
            .captures_iter(&page.content)
            .map(|found| citation(&found, &snapshots)),
    );

    Ok(Json(Note {
        listed: listed(&page),
        citations,
        sources,
        visuals,
        content: page.content,
    }))
}

async fn file(
    State(wiki): State<Wiki>,
    user: User,
    path: Result<Path<String>, PathRejection>,
) -> Result<Response, Error> {
    let Path(path) = path?;

    if !wiki.gitea.files(user.id).await?.contains(&path) {
        return Err(Error::NotFound);
    }

    let (media_type, content) = wiki.gitea.file(user.id, &path).await?;

    Ok((
        [
            (CONTENT_TYPE, media_type),
            (
                CONTENT_SECURITY_POLICY,
                HeaderValue::from_static("default-src 'none'; style-src 'unsafe-inline'; sandbox"),
            ),
            (X_CONTENT_TYPE_OPTIONS, HeaderValue::from_static("nosniff")),
        ],
        content,
    )
        .into_response())
}

async fn files(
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

async fn save(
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

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/wiki-tokens", post(wiki_token))
        .route("/api/wiki/notes", get(notes))
        .route("/api/wiki/notes/{*path}", get(note))
        .route("/api/wiki/files/{*path}", get(file))
        .route("/api/experiments/{name}/files", get(files))
        .route("/api/experiments/{name}/files/{*path}", put(save))
}
