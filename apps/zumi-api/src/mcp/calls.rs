use rmcp::model::{CallToolResult, JsonObject};
use serde::{Deserialize, Serialize};
use sqlx::{PgPool, types::Json};
use uuid::Uuid;

use super::question::Pending;

pub(super) struct Call<'a> {
    pub(super) user: Uuid,
    pub(super) id: &'a str,
    pub(super) tool: &'a str,
    pub(super) arguments: &'a JsonObject,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Response {
    Asked(Pending),
    Finished(CallToolResult),
}

pub(super) struct Kept {
    pub(super) same_call: bool,
    pub(super) response: Option<Json<Response>>,
}

async fn delete_old_calls(pool: &PgPool, user: Uuid) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "DELETE FROM tool_idempotency_keys \
         WHERE user_id = $1 AND created_at < now() - interval '7 days'",
        user
    )
    .execute(pool)
    .await?;

    Ok(())
}

pub(super) async fn create_call(pool: &PgPool, call: &Call<'_>) -> Result<bool, sqlx::Error> {
    delete_old_calls(pool, call.user).await?;

    let created = sqlx::query!(
        "INSERT INTO tool_idempotency_keys (user_id, tool_call_id, tool, arguments) \
         VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
        call.user,
        call.id,
        call.tool,
        Json(call.arguments) as _
    )
    .execute(pool)
    .await?;

    Ok(created.rows_affected() == 1)
}

pub(super) async fn get_call(pool: &PgPool, call: &Call<'_>) -> Result<Option<Kept>, sqlx::Error> {
    sqlx::query_as!(
        Kept,
        r#"
            SELECT
                tool = $3 AND arguments = $4 AS "same_call!",
                response AS "response: Json<Response>"
            FROM tool_idempotency_keys
            WHERE user_id = $1 AND tool_call_id = $2
        "#,
        call.user,
        call.id,
        call.tool,
        Json(call.arguments) as _
    )
    .fetch_optional(pool)
    .await
}

pub(super) async fn update_answered_call(
    pool: &PgPool,
    call: &Call<'_>,
) -> Result<bool, sqlx::Error> {
    let answered = sqlx::query!(
        "UPDATE tool_idempotency_keys SET response = NULL \
         WHERE user_id = $1 AND tool_call_id = $2 AND response ? 'asked'",
        call.user,
        call.id
    )
    .execute(pool)
    .await?;

    Ok(answered.rows_affected() == 1)
}

pub(super) async fn update_asked_call(
    pool: &PgPool,
    call: &Call<'_>,
    pending: &Pending,
) -> Result<(), sqlx::Error> {
    delete_old_calls(pool, call.user).await?;

    sqlx::query!(
        "INSERT INTO tool_idempotency_keys (user_id, tool_call_id, tool, arguments, response) \
         VALUES ($1, $2, $3, $4, jsonb_build_object('asked', $5::jsonb)) \
         ON CONFLICT (user_id, tool_call_id) DO UPDATE SET response = excluded.response",
        call.user,
        call.id,
        call.tool,
        Json(call.arguments) as _,
        Json(pending) as _
    )
    .execute(pool)
    .await?;

    Ok(())
}

pub(super) async fn update_finished_call(
    pool: &PgPool,
    call: &Call<'_>,
    result: &CallToolResult,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE tool_idempotency_keys SET response = jsonb_build_object('finished', $3::jsonb) \
         WHERE user_id = $1 AND tool_call_id = $2",
        call.user,
        call.id,
        Json(result) as _
    )
    .execute(pool)
    .await?;

    Ok(())
}

pub(super) async fn delete_call(pool: &PgPool, call: &Call<'_>) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "DELETE FROM tool_idempotency_keys WHERE user_id = $1 AND tool_call_id = $2",
        call.user,
        call.id
    )
    .execute(pool)
    .await?;

    Ok(())
}
