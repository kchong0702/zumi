mod catalog;
mod error;
mod skill;

use std::{collections::HashMap, sync::Arc};

use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::{get, put},
};
use keycloak_auth::User;
use rmcp::model::Skill;
use serde::{Deserialize, Serialize};
use sqlx::{PgPool, types};
use uuid::Uuid;

use crate::state::AppState;

pub(crate) use catalog::Catalog;
pub(crate) use error::Error;
pub use error::{CatalogError, Problem, SkillError};

use catalog::{Content, Item, Kind, Permission};
use skill::SkillFiles;

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    BuiltIn,
    Available,
    Active,
    UpdateAvailable,
}

#[derive(Serialize)]
struct ProviderName {
    id: String,
    name: String,
}

#[derive(Serialize)]
struct Listed {
    id: String,
    kind: Kind,
    name: String,
    description: String,
    category: String,
    version: String,
    publisher: String,
    instruction: Option<String>,
    transport: Option<String>,
    url: Option<String>,
    tools: Vec<String>,
    permissions: Vec<Permission>,
    status: Status,
    provider: Option<ProviderName>,
    account: Option<String>,
}

impl Listed {
    fn new(item: &Item, installed: Option<&str>) -> Self {
        let (instruction, status) = match (&item.content, installed) {
            (Content::BuiltIn { instruction }, _) => (instruction, Status::BuiltIn),
            (Content::Skill { instruction, .. }, None) => (instruction, Status::Available),
            (Content::Skill { instruction, .. }, Some(version)) if version == item.version => {
                (instruction, Status::Active)
            }
            (Content::Skill { instruction, .. }, Some(_)) => (instruction, Status::UpdateAvailable),
        };

        Self {
            id: item.id.clone(),
            kind: item.kind,
            name: item.name.clone(),
            description: item.description.clone(),
            category: item.category.clone(),
            version: item.version.clone(),
            publisher: item.publisher.clone(),
            instruction: Some(instruction.clone()),
            transport: None,
            url: None,
            tools: Vec::new(),
            permissions: item.permissions.clone(),
            status,
            provider: None,
            account: None,
        }
    }
}

#[derive(Deserialize)]
struct Approval {
    version: String,
}

#[derive(Clone)]
pub(crate) struct Marketplace {
    catalog: Arc<Catalog>,
    pool: PgPool,
}

impl Marketplace {
    pub(crate) fn new(catalog: Catalog, pool: PgPool) -> Self {
        Self {
            catalog: Arc::new(catalog),
            pool,
        }
    }

    async fn list(&self, user: Uuid) -> Result<Vec<Listed>, Error> {
        let installed: HashMap<String, String> = sqlx::query!(
            "SELECT item_id, version FROM marketplace_installs WHERE user_id = $1",
            user
        )
        .fetch_all(&self.pool)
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

    async fn install(&self, user: Uuid, id: &str, approval: Approval) -> Result<Listed, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        let Content::Skill { digest, files, .. } = &item.content else {
            return Err(Error::BuiltIn);
        };

        if approval.version != item.version {
            return Err(Error::Changed);
        }

        sqlx::query!(
            "INSERT INTO marketplace_installs (user_id, kind, item_id, version, digest, files) \
             VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (user_id, item_id) DO UPDATE \
             SET version = $4, digest = $5, files = $6, approved_at = now()",
            user,
            item.kind as _,
            &item.id,
            &item.version,
            digest,
            types::Json(files) as _
        )
        .execute(&self.pool)
        .await?;

        Ok(Listed::new(item, Some(&item.version)))
    }

    async fn remove(&self, user: Uuid, id: &str) -> Result<Listed, Error> {
        let item = self.catalog.item(id).ok_or(Error::NotFound)?;

        if matches!(item.content, Content::BuiltIn { .. }) {
            return Err(Error::BuiltIn);
        }

        sqlx::query!(
            "DELETE FROM marketplace_installs WHERE user_id = $1 AND item_id = $2",
            user,
            &item.id
        )
        .execute(&self.pool)
        .await?;

        Ok(Listed::new(item, None))
    }

    async fn approved_skills(&self, user: Uuid) -> Result<Vec<(String, SkillFiles)>, Error> {
        let installs = sqlx::query!(
            r#"
                SELECT item_id, digest AS "digest!", files AS "files!: types::Json<SkillFiles>"
                FROM marketplace_installs
                WHERE user_id = $1 AND files IS NOT NULL ORDER BY item_id
            "#,
            user
        )
        .fetch_all(&self.pool)
        .await?;

        Ok(installs
            .into_iter()
            .filter(|install| self.catalog.item(&install.item_id).is_some())
            .filter_map(|install| {
                let (id, types::Json(files)) = (install.item_id, install.files);

                if files.digest() == install.digest {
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

async fn items(
    State(marketplace): State<Marketplace>,
    user: User,
) -> Result<Json<Vec<Listed>>, Error> {
    Ok(Json(marketplace.list(user.id).await?))
}

async fn install(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
    approval: Result<Json<Approval>, JsonRejection>,
) -> Result<Json<Listed>, Error> {
    let Path(id) = id?;
    let Json(approval) = approval?;

    Ok(Json(marketplace.install(user.id, &id, approval).await?))
}

async fn remove(
    State(marketplace): State<Marketplace>,
    user: User,
    id: Result<Path<String>, PathRejection>,
) -> Result<Json<Listed>, Error> {
    let Path(id) = id?;

    Ok(Json(marketplace.remove(user.id, &id).await?))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/marketplace", get(items))
        .route("/api/marketplace/{id}", put(install).delete(remove))
}
