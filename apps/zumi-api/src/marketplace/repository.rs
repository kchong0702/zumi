use sqlx::{PgPool, types::Json};
use uuid::Uuid;

use super::{
    catalog::{Kind, SkillFiles},
    domain::Install,
};

#[derive(Clone)]
pub(crate) struct InstallRepository {
    pool: PgPool,
}

impl InstallRepository {
    pub(crate) fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub(crate) async fn find_all_by_user(
        &self,
        user_id: Uuid,
    ) -> Result<Vec<Install>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT kind, item_id, version, digest, files AS "files: Json<SkillFiles>"
                FROM marketplace_installs WHERE user_id = $1 ORDER BY item_id
            "#,
            user_id
        )
        .fetch_all(&self.pool)
        .await?
        .into_iter()
        .map(|row| {
            Ok(Install {
                user_id,
                kind: row
                    .kind
                    .parse::<Kind>()
                    .map_err(|error| sqlx::Error::Decode(error.into()))?,
                item_id: row.item_id,
                version: row.version,
                digest: row.digest,
                files: row.files.map(|Json(files)| files),
            })
        })
        .collect()
    }

    pub(crate) async fn insert(&self, install: &Install) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO marketplace_installs (user_id, kind, item_id, version, digest, files) \
             VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (user_id, item_id) DO UPDATE \
             SET version = $4, digest = $5, files = $6, approved_at = now()",
            install.user_id,
            <&str>::from(install.kind),
            install.item_id,
            install.version,
            install.digest,
            install.files.as_ref().map(Json) as _
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(crate) async fn delete(&self, user_id: Uuid, item_id: &str) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "DELETE FROM marketplace_installs WHERE user_id = $1 AND item_id = $2",
            user_id,
            item_id
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }
}
