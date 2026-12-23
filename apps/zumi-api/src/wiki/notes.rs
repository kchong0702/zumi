use std::{collections::HashMap, sync::LazyLock};

use axum::{
    Json,
    extract::{Path, State, rejection::PathRejection},
    http::header::{CONTENT_SECURITY_POLICY, CONTENT_TYPE, HeaderValue, X_CONTENT_TYPE_OPTIONS},
    response::{IntoResponse, Response},
};
use keycloak_auth::User;
use regex::{Captures, Regex};
use reqwest::Method;
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;

use crate::history;

use super::{Wiki, error::Error, gitea::Page};

static CITATION: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\[(src_[0-9a-f]{12}):([0-9]+)(?:-([0-9]+))?\]").expect("a valid pattern")
});

static EMBED: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"!\[\[([^\[\]|#]+)").expect("a valid pattern"));

static IMAGE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?:^|/)(img_[0-9a-f]{12})\.[a-z0-9]+$").expect("a valid pattern")
});

static EXPERIMENT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"<!-- experiment ([a-z0-9][a-z0-9-]*) -->").expect("a valid pattern")
});

static SHOWN_RUN: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?m)^> (run_[0-9]+) · ").expect("a valid pattern"));

#[derive(PartialEq, Serialize)]
struct AddedExperiment {
    name: String,
    run: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct ListedNote {
    path: String,
    subject: Option<String>,
    title: String,
    #[serde(with = "time::serde::rfc3339")]
    updated_at: OffsetDateTime,
    source_count: usize,
    experiments: Vec<AddedExperiment>,
}

#[derive(PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
struct Citation {
    marker: String,
    source_id: String,
    quote: Option<String>,
    machine_read: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Source {
    id: String,
    kind: String,
    title: Option<String>,
    address: String,
    author: Option<String>,
    licence: Option<String>,
    found_by: String,
    #[serde(with = "time::serde::rfc3339")]
    fetched_at: OffsetDateTime,
    #[serde(with = "time::serde::rfc3339::option")]
    checked_at: Option<OffsetDateTime>,
    file_id: Option<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Visual {
    target: String,
    path: String,
    source_id: Option<String>,
}

#[derive(Serialize)]
pub(super) struct Note {
    #[serde(flatten)]
    listed: ListedNote,
    content: String,
    citations: Vec<Citation>,
    sources: Vec<Source>,
    visuals: Vec<Visual>,
}

fn is_note(path: &str) -> bool {
    path.strip_suffix(".md").is_some()
        && !["sources/", "media/", "experiments/"]
            .iter()
            .any(|folder| path.starts_with(folder))
}

fn unique<T: PartialEq>(found: impl Iterator<Item = T>) -> Vec<T> {
    let mut kept = Vec::new();
    for item in found {
        if !kept.contains(&item) {
            kept.push(item);
        }
    }

    kept
}

fn cited(content: &str) -> Vec<String> {
    unique(
        CITATION
            .captures_iter(content)
            .map(|found| found[1].to_owned()),
    )
}

fn added_experiments(content: &str) -> Vec<AddedExperiment> {
    unique(EXPERIMENT.captures_iter(content).filter_map(|found| {
        let name = &found[1];
        let (_, rest) = content.split_once(&found[0])?;
        let (block, _) = rest.split_once(&format!("<!-- /experiment {name} -->"))?;

        Some(AddedExperiment {
            name: name.to_owned(),
            run: SHOWN_RUN.captures(block)?[1].to_owned(),
        })
    }))
}

fn listed(page: &Page) -> ListedNote {
    let (folder, file) = page
        .path
        .rsplit_once('/')
        .unwrap_or_else(|| ("", &page.path));

    ListedNote {
        subject: folder
            .split('/')
            .next()
            .filter(|subject| !subject.is_empty())
            .map(str::to_owned),
        title: page
            .content
            .lines()
            .find_map(|line| line.strip_prefix("# "))
            .unwrap_or_else(|| file.trim_end_matches(".md"))
            .trim()
            .to_owned(),
        updated_at: page.updated_at,
        source_count: cited(&page.content).len(),
        experiments: added_experiments(&page.content),
        path: page.path.clone(),
    }
}

fn citation(found: &Captures, snapshots: &HashMap<String, String>) -> Citation {
    let line = |group| {
        found
            .get(group)
            .and_then(|number| number.as_str().parse::<usize>().ok())
    };

    let first = line(2);
    let last = line(3).or(first);

    let (front, body) = snapshots
        .get(&found[1])
        .and_then(|snapshot| snapshot.split_once("\n---\n\n"))
        .unwrap_or_default();

    let numbered: Vec<&str> = body.lines().collect();

    let quote = first
        .zip(last)
        .and_then(|(first, last)| numbered.get(first.checked_sub(1)?..last))
        .map(|lines| {
            lines
                .iter()
                .map(|line| line.split_once("] ").map_or("", |(_, text)| text))
                .collect::<Vec<_>>()
                .join("\n")
        });

    Citation {
        marker: found[0].to_owned(),
        source_id: found[1].to_owned(),
        quote,
        machine_read: front
            .lines()
            .filter_map(|line| line.strip_prefix("- ")?.parse::<usize>().ok())
            .any(|line| Some(line) >= first && Some(line) <= last),
    }
}

fn visual(target: &str, files: &[String]) -> Option<Visual> {
    let path = files.iter().find(|path| *path == target).or_else(|| {
        files
            .iter()
            .find(|path| path.ends_with(&format!("/{target}")))
    })?;

    (!is_note(path)).then(|| Visual {
        target: target.to_owned(),
        path: path.clone(),
        source_id: IMAGE.captures(path).map(|found| found[1].to_owned()),
    })
}

pub(super) async fn notes(
    State(wiki): State<Wiki>,
    user: User,
) -> Result<Json<Vec<ListedNote>>, Error> {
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

pub(super) async fn note(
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
        let request = wiki.history.request(Method::GET, "sources").query(&query);

        wiki.history
            .send(&user, request)
            .await
            .map_err(history::Error::loading_note_sources)?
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

pub(super) async fn file(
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
