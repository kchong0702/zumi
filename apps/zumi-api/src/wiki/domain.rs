use std::{collections::HashMap, sync::LazyLock};

use regex::{Captures, Regex};
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;

pub(super) static CITATION: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\[(src_[0-9a-f]{12}):([0-9]+)(?:-([0-9]+))?\]").expect("a valid pattern")
});

pub(super) static EMBED: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"!\[\[([^\[\]|#]+)").expect("a valid pattern"));

static IMAGE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?:^|/)(img_[0-9a-f]{12})\.[a-z0-9]+$").expect("a valid pattern")
});

static EXPERIMENT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"<!-- experiment ([a-z0-9][a-z0-9-]*) -->").expect("a valid pattern")
});

static SHOWN_RUN: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?m)^> (run_[0-9]+) · ").expect("a valid pattern"));

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct WikiToken {
    pub(crate) repo_url: String,
    pub(crate) access_token: String,
    pub(crate) expires_in: u64,
}

pub(crate) struct Page {
    pub(crate) path: String,
    pub(crate) content: String,
    pub(crate) updated_at: OffsetDateTime,
}

#[derive(Serialize)]
pub(crate) struct CodeFile {
    pub(crate) path: String,
    pub(crate) sha: String,
    pub(crate) content: Option<String>,
}

#[derive(PartialEq, Serialize)]
struct AddedExperiment {
    name: String,
    run: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct ListedNote {
    path: String,
    subject: Option<String>,
    title: String,
    #[serde(with = "time::serde::rfc3339")]
    pub(super) updated_at: OffsetDateTime,
    source_count: usize,
    experiments: Vec<AddedExperiment>,
}

#[derive(PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Citation {
    marker: String,
    source_id: String,
    quote: Option<String>,
    machine_read: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Source {
    pub(super) id: String,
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
pub(crate) struct Visual {
    target: String,
    path: String,
    pub(super) source_id: Option<String>,
}

#[derive(Serialize)]
pub(crate) struct Note {
    #[serde(flatten)]
    pub(super) listed: ListedNote,
    pub(super) content: String,
    pub(super) citations: Vec<Citation>,
    pub(super) sources: Vec<Source>,
    pub(super) visuals: Vec<Visual>,
}

pub(super) fn is_note(path: &str) -> bool {
    path.strip_suffix(".md").is_some()
        && !["sources/", "media/", "experiments/"]
            .iter()
            .any(|folder| path.starts_with(folder))
}

pub(super) fn unique<T: PartialEq>(found: impl Iterator<Item = T>) -> Vec<T> {
    let mut kept = Vec::new();
    for item in found {
        if !kept.contains(&item) {
            kept.push(item);
        }
    }

    kept
}

pub(super) fn cited(content: &str) -> Vec<String> {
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

pub(super) fn listed(page: &Page) -> ListedNote {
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

pub(super) fn citation(found: &Captures, snapshots: &HashMap<String, String>) -> Citation {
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

pub(super) fn visual(target: &str, files: &[String]) -> Option<Visual> {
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
