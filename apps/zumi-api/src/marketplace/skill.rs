use std::{collections::BTreeMap, fs, io, path::Path};

use rmcp::model::{
    SKILL_MD, Skill, SkillFrontmatter, SkillResource, SkillResources, sha256_digest,
};
use serde::{Deserialize, Serialize};

use super::error::SkillError;

fn uri(id: &str, path: &str) -> String {
    format!("skill://{id}/{path}")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(transparent)]
pub(crate) struct SkillFiles(BTreeMap<String, String>);

impl SkillFiles {
    fn add(&mut self, folder: &Path, prefix: &str) -> io::Result<()> {
        for entry in fs::read_dir(folder)? {
            let entry = entry?;
            let name = entry.file_name().to_string_lossy().into_owned();

            if name.starts_with('.') {
                continue;
            }

            let path = format!("{prefix}{name}");

            if entry.file_type()?.is_dir() {
                self.add(&entry.path(), &format!("{path}/"))?;
            } else {
                self.0.insert(path, fs::read_to_string(entry.path())?);
            }
        }

        Ok(())
    }

    pub(super) fn read(folder: &Path) -> io::Result<Self> {
        let mut files = Self(BTreeMap::new());
        files.add(folder, "")?;

        Ok(files)
    }

    pub(super) fn digest(&self) -> String {
        let listed: Vec<String> = self
            .0
            .iter()
            .map(|(path, text)| format!("{}  {path}\n", sha256_digest(text.as_bytes())))
            .collect();

        sha256_digest(listed.concat().as_bytes())
    }

    pub(super) fn manifest(&self, id: &str) -> Result<Skill, SkillError> {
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

    pub(super) fn text(&self, id: &str, asked: &str) -> Option<&str> {
        self.0
            .iter()
            .find(|(path, _)| uri(id, path) == asked)
            .map(|(_, text)| text.as_str())
    }
}
