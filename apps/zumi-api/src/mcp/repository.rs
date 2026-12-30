use rmcp::model::CallToolResult;
use sqlx::{PgPool, types::Json};

use super::domain::ToolCall;

#[derive(Clone)]
pub(crate) struct ToolCallRepository {
    pool: PgPool,
}

impl ToolCallRepository {
    pub(crate) fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub(crate) async fn find(
        &self,
        call: &ToolCall,
    ) -> Result<Option<CallToolResult>, sqlx::Error> {
        let stored = sqlx::query_scalar!(
            r#"
                SELECT response AS "response!: Json<CallToolResult>" FROM tool_idempotency_keys
                WHERE user_id = $1 AND tool_call_id = $2 AND tool = $3 AND arguments = $4
            "#,
            call.user_id,
            &call.id,
            &call.tool,
            Json(&call.arguments) as _
        )
        .fetch_optional(&self.pool)
        .await?;

        Ok(stored.map(|Json(result)| result))
    }

    pub(crate) async fn insert(
        &self,
        call: &ToolCall,
        result: &CallToolResult,
    ) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO tool_idempotency_keys (user_id, tool_call_id, tool, arguments, response) \
             VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING",
            call.user_id,
            &call.id,
            &call.tool,
            Json(&call.arguments) as _,
            Json(result) as _
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }
}
