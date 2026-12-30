use std::{
    collections::{BTreeMap, HashSet},
    fs, io,
    path::Path,
};

use super::{
    domain::{Content, Entry, Item, SkillFiles},
    error::{CatalogError, Problem},
};

fn add(files: &mut BTreeMap<String, String>, folder: &Path, prefix: &str) -> io::Result<()> {
    for entry in fs::read_dir(folder)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();

        if name.starts_with('.') {
            continue;
        }

        let path = format!("{prefix}{name}");

        if entry.file_type()?.is_dir() {
            add(files, &entry.path(), &format!("{path}/"))?;
        } else {
            files.insert(path, fs::read_to_string(entry.path())?);
        }
    }

    Ok(())
}

fn read(folder: &Path) -> io::Result<SkillFiles> {
    let mut files = BTreeMap::new();
    add(&mut files, folder, "")?;

    Ok(SkillFiles(files))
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
                Item::new(entry, |id| read(&skills.join(id)), providers)
            } else {
                Err(Problem::Repeated)
            };

            let item = item.and_then(|item| {
                if let Content::Server(server) = &item.content {
                    for tool in server.tools.iter().map(|tool| item.exposed(tool)) {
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

    pub(crate) fn items(&self) -> &[Item] {
        &self.0
    }

    pub(crate) fn item(&self, id: &str) -> Option<&Item> {
        self.0.iter().find(|item| item.id == id)
    }
}
