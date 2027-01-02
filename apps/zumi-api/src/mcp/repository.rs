use std::time::Duration;

use sqlx::{PgPool, types::Json};
use uuid::Uuid;

use super::domain::{Kept, Response, ToolCall};

#[derive(Clone)]
pub(crate) struct ToolCallRepository {
    pool: PgPool,
}

impl ToolCallRepository {
    pub(crate) fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub(crate) async fn find(&self, call: &ToolCall) -> Result<Option<Kept>, sqlx::Error> {
        let kept = sqlx::query!(
            r#"
                SELECT
                    tool = $3 AND arguments = $4 AS "same_call!",
                    response
                FROM tool_idempotency_keys
                WHERE user_id = $1 AND tool_call_id = $2
            "#,
            call.user_id,
            &call.id,
            &call.tool,
            Json(&call.arguments) as _
        )
        .fetch_optional(&self.pool)
        .await?;

        kept.map(|kept| {
            Ok(Kept {
                same_call: kept.same_call,
                response: kept
                    .response
                    .map(serde_json::from_value)
                    .transpose()
                    .map_err(|error| sqlx::Error::Decode(error.into()))?,
            })
        })
        .transpose()
    }

    pub(crate) async fn insert(
        &self,
        call: &ToolCall,
        response: Option<&Response>,
    ) -> Result<bool, sqlx::Error> {
        let inserted = sqlx::query!(
            "INSERT INTO tool_idempotency_keys (user_id, tool_call_id, tool, arguments, response) \
             VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING",
            call.user_id,
            &call.id,
            &call.tool,
            Json(&call.arguments) as _,
            response.map(Json) as _
        )
        .execute(&self.pool)
        .await?;

        Ok(inserted.rows_affected() == 1)
    }

    pub(crate) async fn update(
        &self,
        call: &ToolCall,
        response: Option<&Response>,
        expected: Option<&Response>,
    ) -> Result<bool, sqlx::Error> {
        let updated = sqlx::query!(
            "UPDATE tool_idempotency_keys SET response = $3 \
             WHERE user_id = $1 AND tool_call_id = $2 AND response IS NOT DISTINCT FROM $4",
            call.user_id,
            &call.id,
            response.map(Json) as _,
            expected.map(Json) as _
        )
        .execute(&self.pool)
        .await?;

        Ok(updated.rows_affected() == 1)
    }

    pub(crate) async fn delete(&self, call: &ToolCall) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "DELETE FROM tool_idempotency_keys WHERE user_id = $1 AND tool_call_id = $2",
            call.user_id,
            &call.id
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(crate) async fn delete_older_than(
        &self,
        user_id: Uuid,
        age: Duration,
    ) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "DELETE FROM tool_idempotency_keys WHERE user_id = $1 AND created_at < now() - $2::interval",
            user_id,
            age as _
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }
}
