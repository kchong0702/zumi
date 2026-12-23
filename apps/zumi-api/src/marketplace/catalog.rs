use std::{collections::HashSet, fs, path::Path};

use serde::{Deserialize, Serialize};

use super::{
    error::{CatalogError, Problem, SkillError},
    skill::SkillFiles,
};

/// What is wrong with one entry of the marketplace's catalog.

/// Why the marketplace's catalog could not be loaded.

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

impl Item {
    fn new(entry: Entry, skills: &Path) -> Result<Self, Problem> {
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

        let instruction = entry.instruction.ok_or(Problem::NoInstruction)?;

        let content = match (entry.built_in, entry.digest) {
            (true, Some(_)) => return Err(Problem::BuiltInDigest),
            (true, None) => Content::BuiltIn { instruction },
            (false, pinned) => {
                let files = SkillFiles::read(&skills.join(&entry.id)).map_err(SkillError::from)?;
                files.manifest(&entry.id)?;
                let digest = files.digest();

                match pinned {
                    None => return Err(Problem::NoDigest(digest)),
                    Some(pinned) if pinned != digest => return Err(Problem::Digest(digest)),
                    Some(_) => Content::Skill {
                        instruction,
                        digest,
                        files,
                    },
                }
            }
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
}

pub(crate) struct Catalog(Vec<Item>);

impl Catalog {
    pub(crate) fn load(path: &Path) -> Result<Self, CatalogError> {
        let entries: Vec<Entry> = yaml_serde::from_str(&fs::read_to_string(path)?)?;
        let skills = path.with_file_name("catalog").join("skills");
        let mut ids = HashSet::new();
        let mut items = Vec::new();
        for entry in entries {
            let id = entry.id.clone();

            let item = if ids.insert(id.clone()) {
                Item::new(entry, &skills)
            } else {
                Err(Problem::Repeated)
            };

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
