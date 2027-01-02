use std::{collections::HashMap, sync::Arc};

use rmcp::model::Skill;
use sqlx::PgPool;
use uuid::Uuid;

use super::{
    catalog::{Catalog, Content, SkillFiles},
    domain::{Approval, Install, Listed},
    error::Error,
    repository::InstallRepository,
};

#[derive(Clone)]
pub(crate) struct Marketplace {
    catalog: Arc<Catalog>,
    installs: InstallRepository,
}

impl Marketplace {
    pub(crate) fn new(catalog: Catalog, pool: PgPool) -> Self {
        Self {
            catalog: Arc::new(catalog),
            installs: InstallRepository::new(pool),
        }
    }

    pub(crate) async fn list(&self, user: Uuid) -> Result<Vec<Listed>, Error> {
        let installed: HashMap<String, String> = self
            .installs
            .find_all_by_user(user)
            .await?
            .into_iter()
            .map(|install| (install.item_id, install.version))
            .collect();

        Ok(self
            .catalog
            .items()
            .iter()
            .map(|item| Listed::new(item, installed.get(&item.id).map(String::as_str)))
            .collect())
    }

    pub(crate) async fn install(
        &self,
        user: Uuid,
        id: &str,
        approval: Approval,
    ) -> Result<Listed, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        let Content::Skill { digest, files, .. } = &item.content else {
            return Err(Error::BuiltIn);
        };

        if approval.version != item.version {
            return Err(Error::Changed);
        }

        self.installs
            .insert(&Install {
                user_id: user,
                kind: item.kind,
                item_id: item.id.clone(),
                version: item.version.clone(),
                digest: Some(digest.clone()),
                files: Some(files.clone()),
            })
            .await?;

        Ok(Listed::new(item, Some(&item.version)))
    }

    pub(crate) async fn remove(&self, user: Uuid, id: &str) -> Result<Listed, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        if matches!(item.content, Content::BuiltIn { .. }) {
            return Err(Error::BuiltIn);
        }

        self.installs.delete(user, &item.id).await?;

        Ok(Listed::new(item, None))
    }

    async fn approved_skills(&self, user: Uuid) -> Result<Vec<(String, SkillFiles)>, Error> {
        Ok(self
            .installs
            .find_all_by_user(user)
            .await?
            .into_iter()
            .filter(|install| self.catalog.item(&install.item_id).is_some())
            .filter_map(|install| {
                let (id, digest, files) = (install.item_id, install.digest?, install.files?);

                if files.digest() == digest {
                    Some((id, files))
                } else {
                    tracing::error!(%user, id, "an installed skill's files don't match its digest");
                    None
                }
            })
            .collect())
    }

    pub(crate) async fn skills(&self, user: Uuid) -> Result<Vec<Skill>, Error> {
        Ok(self
            .approved_skills(user)
            .await?
            .into_iter()
            .filter_map(|(id, files)| {
                files
                    .manifest(&id)
                    .inspect_err(|error| {
                        tracing::error!(%error, id, "an installed skill can't be served");
                    })
                    .ok()
            })
            .collect())
    }

    pub(crate) async fn skill_text(&self, user: Uuid, uri: &str) -> Result<Option<String>, Error> {
        Ok(self
            .approved_skills(user)
            .await?
            .iter()
            .find_map(|(id, files)| files.text(id, uri).map(str::to_owned)))
    }
}
