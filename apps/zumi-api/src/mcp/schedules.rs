use axum::http::request::Parts;
use keycloak_auth::User;
use rmcp::{
    ErrorData,
    handler::server::{common::Extension, wrapper::Parameters},
    tool, tool_router,
};
use schemars::JsonSchema;
use serde::Deserialize;
use uuid::Uuid;

use super::{Error, Mcp, RUN_ID, TOOL_CALL_ID};
use crate::schedules::{Change, NewJob};

#[derive(Deserialize, JsonSchema)]
struct ChangeArgs {
    /// The job's id, from `list_schedules`
    id: Uuid,
    #[serde(flatten)]
    change: Change,
}

#[derive(Deserialize, JsonSchema)]
struct DeleteArgs {
    /// The job's id, from `list_schedules`
    id: Uuid,
}

fn user_of(parts: &Parts) -> Result<Uuid, Error> {
    parts
        .extensions
        .get::<User>()
        .map(|user| user.id)
        .ok_or(Error::NoUser)
}

#[tool_router(router = schedule_tools, vis = "pub(super)")]
impl Mcp {
    /// Schedules a job that you do for the user on your own at a set time, once or repeating. Once
    /// a day is the most often a job can repeat.
    #[tool(annotations(read_only_hint = false, destructive_hint = false))]
    async fn create_schedule(
        &self,
        Extension(parts): Extension<Parts>,
        Parameters(job): Parameters<NewJob>,
    ) -> Result<String, ErrorData> {
        let header = |name| {
            parts
                .headers
                .get(name)
                .and_then(|value| value.to_str().ok())
        };

        let call = header(RUN_ID)
            .and_then(|run| Uuid::parse_str(run).ok())
            .zip(header(TOOL_CALL_ID));

        let id = call.map_or_else(
            || Uuid::from_u128(rand::random()),
            |(run, call_id)| Uuid::new_v5(&run, call_id.as_bytes()),
        );

        let job = self.schedules.create(user_of(&parts)?, id, job).await?;

        Ok(format!("Scheduled.\n\n{job}"))
    }

    /// Lists the user's scheduled jobs: what each does, when, its next run and how the last one
    /// went.
    #[tool(annotations(read_only_hint = true))]
    async fn list_schedules(
        &self,
        Extension(parts): Extension<Parts>,
    ) -> Result<String, ErrorData> {
        let jobs = self.schedules.list(user_of(&parts)?).await?;

        if jobs.is_empty() {
            return Ok("The user has no scheduled jobs.".into());
        }

        Ok(jobs
            .iter()
            .map(ToString::to_string)
            .collect::<Vec<_>>()
            .join("\n"))
    }

    /// Changes, pauses or resumes one of the user's scheduled jobs. Give only what changes.
    #[tool(annotations(read_only_hint = false, destructive_hint = false))]
    async fn update_schedule(
        &self,
        Extension(parts): Extension<Parts>,
        Parameters(ChangeArgs { id, change }): Parameters<ChangeArgs>,
    ) -> Result<String, ErrorData> {
        let job = self
            .schedules
            .change(user_of(&parts)?, id, change, None)
            .await?;

        Ok(format!("Changed.\n\n{job}"))
    }

    /// Deletes one of the user's scheduled jobs for good.
    #[tool(annotations(read_only_hint = false, destructive_hint = true))]
    async fn delete_schedule(
        &self,
        Extension(parts): Extension<Parts>,
        Parameters(DeleteArgs { id }): Parameters<DeleteArgs>,
    ) -> Result<String, ErrorData> {
        let job = self.schedules.delete(user_of(&parts)?, id).await?;

        Ok(format!("Deleted. The job was:\n\n{job}"))
    }
}
