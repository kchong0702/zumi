use std::{collections::BTreeMap, io};

use reqwest::Url;
use rmcp::model::{
    SKILL_MD, Skill, SkillFrontmatter, SkillResource, SkillResources, sha256_digest,
};
use serde::{Deserialize, Serialize};
use strum::{EnumString, IntoStaticStr};

use super::error::{Problem, SkillError};

#[derive(Clone, Copy, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Access {
    Reads,
    Writes,
    Runs,
    Keys,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Permission {
    kind: Access,
    text: String,
}

#[derive(Clone, Copy, Serialize, Deserialize, EnumString, IntoStaticStr)]
#[serde(rename_all = "snake_case")]
#[strum(serialize_all = "snake_case")]
pub(crate) enum Kind {
    Skill,
    Mcp,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Write {
    pub(crate) name: String,
    pub(crate) tool: Option<String>,
    pub(crate) description: Option<String>,
    #[serde(default)]
    pub(crate) arguments: Vec<String>,
    pub(crate) markdown: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Server {
    pub(crate) url: Url,
    pub(crate) provider: String,
    #[serde(default)]
    pub(crate) scopes: Vec<String>,
    tools: Vec<String>,
    #[serde(default)]
    writes: Vec<Write>,
}

impl Server {
    pub(crate) fn tools(&self) -> impl Iterator<Item = (&String, Option<&Write>)> {
        self.tools
            .iter()
            .map(|tool| (tool, None))
            .chain(self.writes.iter().map(|write| (&write.name, Some(write))))
    }
}

fn uri(id: &str, path: &str) -> String {
    format!("skill://{id}/{path}")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(transparent)]
pub(crate) struct SkillFiles(pub(super) BTreeMap<String, String>);

impl SkillFiles {
    pub(crate) fn digest(&self) -> String {
        let listed: Vec<String> = self
            .0
            .iter()
            .map(|(path, text)| format!("{}  {path}\n", sha256_digest(text.as_bytes())))
            .collect();

        sha256_digest(listed.concat().as_bytes())
    }

    pub(crate) fn manifest(&self, id: &str) -> Result<Skill, SkillError> {
        let front_matter = self
            .0
            .get(SKILL_MD)
            .and_then(|text| text.strip_prefix("---\n"))
            .and_then(|text| text.split_once("\n---\n"))
            .map(|(front_matter, _)| front_matter)
            .ok_or(SkillError::NoFrontmatter)?;

        let skill = Skill::new(
            uri(id, SKILL_MD),
            yaml_serde::from_str::<SkillFrontmatter>(front_matter)?,
            SkillResources::Files(
                self.0
                    .iter()
                    .map(|(path, text)| SkillResource::from_bytes(uri(id, path), text.as_bytes()))
                    .collect(),
            ),
        );

        skill.validate()?;

        Ok(skill)
    }

    pub(crate) fn text(&self, id: &str, asked: &str) -> Option<&str> {
        self.0
            .iter()
            .find(|(path, _)| uri(id, path) == asked)
            .map(|(_, text)| text.as_str())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Entry {
    pub(super) id: String,
    kind: Kind,
    name: String,
    description: String,
    category: String,
    version: String,
    publisher: String,
    #[serde(default)]
    built_in: bool,
    instruction: Option<String>,
    digest: Option<String>,
    server: Option<Server>,
    permissions: Vec<Permission>,
}

pub(crate) enum Content {
    BuiltIn {
        instruction: String,
    },
    Skill {
        instruction: String,
        digest: String,
        files: SkillFiles,
    },
    Server(Server),
}

pub(crate) struct Item {
    pub(crate) id: String,
    pub(crate) kind: Kind,
    pub(crate) name: String,
    pub(crate) description: String,
    pub(crate) category: String,
    pub(crate) version: String,
    pub(crate) publisher: String,
    pub(crate) permissions: Vec<Permission>,
    pub(crate) content: Content,
}

fn server(entry: &mut Entry, providers: &[&str]) -> Result<Content, Problem> {
    let server = entry
        .server
        .take()
        .filter(|_| !entry.built_in && entry.instruction.is_none() && entry.digest.is_none())
        .ok_or(Problem::NotAServer)?;

    if server.url.scheme() != "https" && server.url.host_str() != Some("127.0.0.1") {
        return Err(Problem::ServerUrl);
    }

    if !providers.contains(&server.provider.as_str()) {
        return Err(Problem::Provider(server.provider));
    }

    if server.tools.is_empty() {
        return Err(Problem::Empty("tools"));
    }

    Ok(Content::Server(server))
}

fn skill(
    entry: &mut Entry,
    read: impl FnOnce(&str) -> io::Result<SkillFiles>,
) -> Result<Content, Problem> {
    if entry.server.is_some() {
        return Err(Problem::SkillServer);
    }

    let instruction = entry.instruction.take().ok_or(Problem::NoInstruction)?;

    if entry.built_in {
        return match entry.digest {
            Some(_) => Err(Problem::BuiltInDigest),
            None => Ok(Content::BuiltIn { instruction }),
        };
    }

    let files = read(&entry.id).map_err(SkillError::from)?;
    files.manifest(&entry.id)?;
    let digest = files.digest();

    match entry.digest.take() {
        None => Err(Problem::NoDigest(digest)),
        Some(pinned) if pinned != digest => Err(Problem::Digest(digest)),
        Some(_) => Ok(Content::Skill {
            instruction,
            digest,
            files,
        }),
    }
}

impl Item {
    pub(super) fn new(
        mut entry: Entry,
        read: impl FnOnce(&str) -> io::Result<SkillFiles>,
        providers: &[&str],
    ) -> Result<Self, Problem> {
        for (field, text) in [
            ("id", &entry.id),
            ("name", &entry.name),
            ("description", &entry.description),
            ("category", &entry.category),
            ("version", &entry.version),
            ("publisher", &entry.publisher),
        ] {
            if text.trim().is_empty() {
                return Err(Problem::Empty(field));
            }
        }

        if entry.permissions.is_empty() {
            return Err(Problem::Empty("permissions"));
        }

        let content = match entry.kind {
            Kind::Skill => skill(&mut entry, read)?,
            Kind::Mcp => server(&mut entry, providers)?,
        };

        Ok(Self {
            id: entry.id,
            kind: entry.kind,
            name: entry.name,
            description: entry.description,
            category: entry.category,
            version: entry.version,
            publisher: entry.publisher,
            permissions: entry.permissions,
            content,
        })
    }

    pub(crate) fn exposed(&self, tool: &str) -> String {
        format!("{}_{tool}", self.id.replace('-', "_"))
    }
}
