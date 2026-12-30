use sqlx::{PgConnection, types::Json};
use uuid::Uuid;

use super::{
    catalog::{Kind, SkillFiles},
    domain::Install,
};

pub(crate) struct InstallRepository<'c> {
    connection: &'c mut PgConnection,
}

impl<'c> InstallRepository<'c> {
    pub(crate) fn new(connection: &'c mut PgConnection) -> Self {
        Self { connection }
    }

    pub(crate) async fn find_all_by_user(
        &mut self,
        user_id: Uuid,
    ) -> Result<Vec<Install>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT kind, item_id, version, digest, files AS "files: Json<SkillFiles>", tools
                FROM marketplace_installs WHERE user_id = $1 ORDER BY item_id
            "#,
            user_id
        )
        .fetch_all(&mut *self.connection)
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
                tools: row.tools,
            })
        })
        .collect()
    }

    pub(crate) async fn insert(&mut self, install: &Install) -> Result<bool, sqlx::Error> {
        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text, 0))",
            install.user_id
        )
        .execute(&mut *self.connection)
        .await?;

        let replaced = sqlx::query_scalar!(
            r#"
                SELECT EXISTS (
                    SELECT FROM marketplace_installs WHERE user_id = $1 AND item_id = $2
                ) AS "replaced!"
            "#,
            install.user_id,
            install.item_id
        )
        .fetch_one(&mut *self.connection)
        .await?;

        sqlx::query!(
            "INSERT INTO marketplace_installs \
             (user_id, kind, item_id, version, digest, files, tools) \
             VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (user_id, item_id) DO UPDATE \
             SET version = $4, digest = $5, files = $6, tools = $7, approved_at = now()",
            install.user_id,
            <&str>::from(install.kind),
            install.item_id,
            install.version,
            install.digest,
            install.files.as_ref().map(Json) as _,
            install.tools.as_deref()
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(replaced)
    }

    pub(crate) async fn delete(&mut self, user_id: Uuid, item_id: &str) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text, 0))",
            user_id
        )
        .execute(&mut *self.connection)
        .await?;

        sqlx::query!(
            "DELETE FROM marketplace_installs WHERE user_id = $1 AND item_id = $2",
            user_id,
            item_id
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(())
    }
}
