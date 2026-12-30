use std::{collections::BTreeMap, io};

use rmcp::model::{
    SKILL_MD, Skill, SkillFrontmatter, SkillResource, SkillResources, sha256_digest,
};
use serde::{Deserialize, Serialize};
use strum::{EnumString, IntoStaticStr};

use super::error::{Problem, SkillError};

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
pub(crate) struct Permission {
    kind: Access,
    text: String,
}

#[derive(Clone, Copy, Serialize, Deserialize, EnumString, IntoStaticStr)]
#[serde(rename_all = "snake_case")]
#[strum(serialize_all = "snake_case")]
pub(crate) enum Kind {
    Skill,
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

impl Item {
    pub(super) fn new(
        entry: Entry,
        read: impl FnOnce(&str) -> io::Result<SkillFiles>,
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

        let instruction = entry.instruction.ok_or(Problem::NoInstruction)?;

        let content = match (entry.built_in, entry.digest) {
            (true, Some(_)) => return Err(Problem::BuiltInDigest),
            (true, None) => Content::BuiltIn { instruction },
            (false, pinned) => {
                let files = read(&entry.id).map_err(SkillError::from)?;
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
