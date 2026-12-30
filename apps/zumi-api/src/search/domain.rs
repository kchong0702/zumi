use std::fmt::Write;

use serde::Serialize;

use crate::config::{Provider, Site};

use super::error::Failure;

impl Provider {
    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Exa => "exa",
            Self::Tavily => "tavily",
            Self::Brave => "brave",
            Self::Searxng => "searxng",
            Self::PublicSites => "public_sites",
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Exa => "Exa",
            Self::Tavily => "Tavily",
            Self::Brave => "Brave",
            Self::Searxng => {
                "SearXNG, fallback quality: snippets from a metasearch engine, so open a page before you rely on it"
            }
            Self::PublicSites => {
                "public sites: OpenAlex, arXiv, GitHub, Wikipedia and Stack Overflow, each result naming its site"
            }
        }
    }
}

impl Site {
    pub(crate) const ALL: [Self; 5] = [
        Self::Openalex,
        Self::Arxiv,
        Self::Github,
        Self::Wikipedia,
        Self::StackOverflow,
    ];

    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Openalex => "openalex",
            Self::Arxiv => "arxiv",
            Self::Github => "github",
            Self::Wikipedia => "wikipedia",
            Self::StackOverflow => "stack_overflow",
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Hit {
    pub(crate) title: String,
    pub(crate) url: String,
    pub(crate) text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) site: Option<Site>,
}

impl Hit {
    pub(crate) fn new(title: String, url: String, text: String) -> Self {
        Self {
            title,
            url,
            text,
            site: None,
        }
    }
}

#[derive(Serialize)]
pub(crate) struct Tried {
    pub(crate) provider: &'static str,
    pub(crate) failed: bool,
    pub(crate) results: usize,
}

impl Tried {
    pub(crate) fn failures(failures: &[(Provider, Failure)]) -> Vec<Self> {
        failures
            .iter()
            .filter(|(_, failure)| !matches!(failure, Failure::NoKey | Failure::NoUrl))
            .map(|(provider, _)| Self {
                provider: provider.name(),
                failed: true,
                results: 0,
            })
            .collect()
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Found {
    pub(crate) provider: Provider,
    fallback_quality: bool,
    results: Vec<Hit>,
    tried: Vec<Tried>,
}

impl Found {
    pub(crate) fn new(provider: Provider, results: Vec<Hit>, tried: Vec<Tried>) -> Self {
        Self {
            provider,
            fallback_quality: matches!(provider, Provider::Searxng),
            results,
            tried,
        }
    }

    pub(crate) fn listed(&self, query: &str, max_chars: usize) -> String {
        let mut listed = format!(
            "Results for: {query}\nProvider: {}\n",
            self.provider.label()
        );

        for (number, hit) in self.results.iter().enumerate() {
            let text: String = hit.text.chars().take(max_chars).collect();
            let cut = hit.text.chars().count() - text.chars().count();

            let _ = write!(
                listed,
                "\n{}. {}\nURL: {}\n",
                number + 1,
                hit.title,
                hit.url
            );

            if let Some(site) = hit.site {
                let _ = writeln!(listed, "Site: {}", site.name());
            }

            let _ = writeln!(listed, "Snippet:\n{text}");

            if cut > 0 {
                let _ = writeln!(listed, "[cut: {cut} more characters]");
            }
        }

        if self.results.is_empty() {
            listed.push_str("\nNo results.\n");
        }

        listed
    }
}
