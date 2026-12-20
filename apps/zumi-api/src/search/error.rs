use reqwest::StatusCode;

use crate::config::Site;

#[derive(Debug, thiserror::Error)]
pub(crate) enum Failure {
    #[error("no key")]
    NoKey,
    #[error("no URL")]
    NoUrl,
    #[error("answered {0}")]
    Refused(StatusCode),
    #[error("found nothing")]
    NoResults,
    #[error("{}", if .0.is_decode() { "sent an answer that could not be read" } else { "could not be reached" })]
    Http(reqwest::Error),
    #[error("sent an answer that could not be read")]
    Feed(#[from] atom_syndication::Error),
    #[error("{}", listed(.0))]
    Sites(Vec<(Site, Failure)>),
}

impl From<reqwest::Error> for Failure {
    fn from(error: reqwest::Error) -> Self {
        Self::Http(error.without_url())
    }
}

fn listed(failures: &[(Site, Failure)]) -> String {
    failures
        .iter()
        .map(|(site, failure)| format!("{}: {failure}", site.name()))
        .collect::<Vec<_>>()
        .join(", ")
}
