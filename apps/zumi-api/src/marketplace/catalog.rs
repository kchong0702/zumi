use std::{collections::HashSet, fs, path::Path};

use reqwest::Url;
use serde::{Deserialize, Serialize};

use super::{
    error::{CatalogError, Problem, SkillError},
    skill::SkillFiles,
};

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
pub(super) struct Permission {
    kind: Access,
    text: String,
}

#[derive(Clone, Copy, Serialize, Deserialize, sqlx::Type)]
#[serde(rename_all = "snake_case")]
#[sqlx(type_name = "text", rename_all = "snake_case")]
pub(super) enum Kind {
    Skill,
    Mcp,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Write {
    pub(super) name: String,
    pub(super) tool: Option<String>,
    pub(crate) description: Option<String>,
    #[serde(default)]
    pub(crate) arguments: Vec<String>,
    pub(crate) markdown: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Server {
    pub(super) url: Url,
    pub(super) provider: String,
    #[serde(default)]
    pub(super) scopes: Vec<String>,
    tools: Vec<String>,
    #[serde(default)]
    writes: Vec<Write>,
}

impl Server {
    pub(super) fn tools(&self) -> impl Iterator<Item = (&String, Option<&Write>)> {
        self.tools
            .iter()
            .map(|tool| (tool, None))
            .chain(self.writes.iter().map(|write| (&write.name, Some(write))))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    id: String,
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

pub(super) enum Content {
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

pub(super) struct Item {
    pub(super) id: String,
    pub(super) kind: Kind,
    pub(super) name: String,
    pub(super) description: String,
    pub(super) category: String,
    pub(super) version: String,
    pub(super) publisher: String,
    pub(super) permissions: Vec<Permission>,
    pub(super) content: Content,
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

fn skill(entry: &mut Entry, skills: &Path) -> Result<Content, Problem> {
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

    let files = SkillFiles::read(&skills.join(&entry.id)).map_err(SkillError::from)?;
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
    fn new(mut entry: Entry, skills: &Path, providers: &[&str]) -> Result<Self, Problem> {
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
            Kind::Skill => skill(&mut entry, skills)?,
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

    pub(super) fn exposed(&self, tool: &str) -> String {
        format!("{}_{tool}", self.id.replace('-', "_"))
    }
}

pub(crate) struct Catalog(Vec<Item>);

impl Catalog {
    pub(crate) fn load(
        path: &Path,
        providers: &[&str],
        own_tools: &[&str],
    ) -> Result<Self, CatalogError> {
        let entries: Vec<Entry> = yaml_serde::from_str(&fs::read_to_string(path)?)?;
        let skills = path.with_file_name("catalog").join("skills");
        let mut ids = HashSet::new();
        let mut exposed = HashSet::new();
        let mut items = Vec::new();
        for entry in entries {
            let id = entry.id.clone();

            let item = if ids.insert(id.clone()) {
                Item::new(entry, &skills, providers)
            } else {
                Err(Problem::Repeated)
            };

            let item = item.and_then(|item| {
                if let Content::Server(server) = &item.content {
                    for tool in server.tools().map(|(tool, _)| item.exposed(tool)) {
                        if own_tools.contains(&tool.as_str()) {
                            return Err(Problem::OwnTool(tool));
                        }

                        if !exposed.insert(tool.clone()) {
                            return Err(Problem::Tool(tool));
                        }
                    }
                }

                Ok(item)
            });

            items.push(item.map_err(|problem| CatalogError::Item { id, problem })?);
        }

        Ok(Self(items))
    }

    pub(super) fn items(&self) -> &[Item] {
        &self.0
    }

    pub(super) fn item(&self, id: &str) -> Option<&Item> {
        self.0.iter().find(|item| item.id == id)
    }
}
