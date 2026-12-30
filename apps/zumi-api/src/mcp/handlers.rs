use std::{sync::Arc, time::Duration};

use anyhow::Context;
use axum::{
    Router,
    extract::{FromRef, Request, State},
    http::request::Parts,
    middleware::{self, Next},
    response::Response,
    routing::get,
};
use keycloak_auth::{Keycloak, User};
use rmcp::{
    ErrorData, RoleServer, ServerHandler,
    handler::server::{
        common::{Extension, reject_cursor},
        router::tool::ToolRouter,
        tool::ToolCallContext,
        wrapper::Parameters,
    },
    model::{
        CacheScope, CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock,
        GetSkillRequestParams, GetSkillResult, Implementation, ListResourcesResult,
        ListSkillsResult, ListToolsResult, PaginatedRequestParams, ProtocolVersion,
        ReadResourceRequestParams, ReadResourceResponse, ReadResourceResult, Resource,
        ResourceContents, ServerCapabilities, ServerConfig,
    },
    service::RequestContext,
    tool, tool_handler, tool_router,
    transport::streamable_http_server::{
        StreamableHttpServerConfig, StreamableHttpService, session::never::NeverSessionManager,
    },
};
use serde_json::json;
use tokio_util::task::TaskTracker;
use uuid::Uuid;

use crate::{
    auth::RunGrantRepository,
    config,
    schedules::{NewJob, Schedules},
    search::{Search, Tried},
    state::AppState,
    uploads,
};

use super::{
    connected::ConnectedTools,
    domain::{
        self, CALLS_KEPT_FOR, CHOICE, CONNECTED_SCOPE, ChangeArgs, DeleteArgs, Kept, RUN_ID,
        TOOL_CALL_ID, ToolCall, WebSearchArgs, grants, may_use,
    },
    error::{Error, Refusal},
    repository::ToolCallRepository,
};

#[derive(Clone)]
struct Mcp {
    search: Arc<Search>,
    schedules: Schedules,
    connected: ConnectedTools,
    calls: ToolCallRepository,
    tool_router: ToolRouter<Self>,
    tasks: TaskTracker,
}

#[tool_router]
impl Mcp {
    /// Searches the web. Each result has a title, a URL and a short snippet, and the answer names
    /// the provider that found them.
    #[tool(annotations(read_only_hint = true))]
    async fn web_search(
        &self,
        Parameters(args): Parameters<WebSearchArgs>,
    ) -> Result<CallToolResult, ErrorData> {
        let limits = &self.search.config;

        let Some(count) = args
            .count
            .map_or(Ok(limits.default_results), u8::try_from)
            .ok()
            .filter(|count| (1..=limits.max_results).contains(count))
        else {
            return Err(Error::Count(limits.max_results).into());
        };

        match self.search.web(&args.query, count).await {
            Ok(found) => {
                let mut result = CallToolResult::success(vec![ContentBlock::text(
                    found.listed(&args.query, limits.max_text_chars),
                )]);

                result.structured_content =
                    Some(serde_json::to_value(&found).map_err(Error::from)?);

                Ok(result)
            }
            Err(failures) => {
                let tried = Tried::failures(&failures);

                let failures = failures
                    .iter()
                    .map(|(provider, failure)| format!("{}: {failure}", provider.name()))
                    .collect::<Vec<_>>()
                    .join("; ");

                let mut result = CallToolResult::error(vec![ContentBlock::text(format!(
                    "Search failed. {failures}"
                ))]);

                result.structured_content = Some(json!({ "tried": tried }));

                Ok(result)
            }
        }
    }
}

fn user_of(parts: &Parts) -> Result<Uuid, Error> {
    parts
        .extensions
        .get::<User>()
        .map(|user| user.id)
        .ok_or(Error::NoUser)
}

fn caller(context: &RequestContext<RoleServer>) -> Result<&User, Error> {
    context
        .extensions
        .get::<Parts>()
        .and_then(|parts| parts.extensions.get::<User>())
        .ok_or(Error::NoUser)
}

#[tool_router(router = schedule_tools)]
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

#[tool_handler(router = self.tool_router)]
impl ServerHandler for Mcp {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(
            ServerCapabilities::builder()
                .enable_tools()
                .enable_resources()
                .enable_skills()
                .build(),
        )
        .with_server_info(Implementation::from_build_env())
    }

    async fn list_tools(
        &self,
        request: Option<PaginatedRequestParams>,
        context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        let _running = self.tasks.token();
        reject_cursor(request.as_ref())?;
        let user = caller(&context)?;
        let mut tools = self.tool_router.list_all();
        tools.retain(|tool| may_use(user, &tool.name));

        if grants(user, CONNECTED_SCOPE) {
            tools.extend(self.connected.tools(user.id).await);
        }

        let mut listed = ListToolsResult::with_all_items(tools);

        if context
            .protocol_version()
            .is_some_and(|version| version >= ProtocolVersion::V_2026_07_28)
        {
            listed.ttl_ms = Some(0);
            listed.cache_scope = Some(CacheScope::Private);
        }

        Ok(listed)
    }

    async fn list_skills(
        &self,
        _: Option<PaginatedRequestParams>,
        context: RequestContext<RoleServer>,
    ) -> Result<ListSkillsResult, ErrorData> {
        Ok(ListSkillsResult::with_all_items(
            self.connected
                .marketplace
                .skills(caller(&context)?.id)
                .await?,
        ))
    }

    async fn get_skill(
        &self,
        request: GetSkillRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<GetSkillResult, ErrorData> {
        self.connected
            .marketplace
            .skills(caller(&context)?.id)
            .await?
            .into_iter()
            .find(|skill| skill.uri == request.uri)
            .map(GetSkillResult::new)
            .ok_or_else(|| Error::NoSkill.into())
    }

    async fn list_resources(
        &self,
        _: Option<PaginatedRequestParams>,
        context: RequestContext<RoleServer>,
    ) -> Result<ListResourcesResult, ErrorData> {
        Ok(ListResourcesResult::with_all_items(
            self.connected
                .marketplace
                .skills(caller(&context)?.id)
                .await?
                .into_iter()
                .map(|skill| {
                    let name = skill.name().to_owned();
                    Resource::new(skill.uri, name).with_mime_type("text/markdown")
                })
                .collect(),
        ))
    }

    async fn read_resource(
        &self,
        request: ReadResourceRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<ReadResourceResponse, ErrorData> {
        let text = self
            .connected
            .marketplace
            .skill_text(caller(&context)?.id, &request.uri)
            .await?
            .ok_or_else(|| ErrorData::resource_not_found("There is no such file.", None))?;

        Ok(ReadResourceResult::new(vec![ResourceContents::text(text, request.uri)]).into())
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let _running = self.tasks.token();
        let user = caller(&context)?;

        let header = |name| {
            context
                .extensions
                .get::<Parts>()
                .and_then(|parts| parts.headers.get(name))
                .and_then(|value| value.to_str().ok())
                .map(str::to_owned)
        };

        let call_id = header(TOOL_CALL_ID).filter(|id| !id.is_empty());

        if !may_use(user, &request.name) {
            if !grants(user, CONNECTED_SCOPE) {
                return Err(Error::OutOfScope.into());
            }

            let call_id = call_id.ok_or(Error::NoCallId)?;

            return Ok(self
                .connected
                .call(
                    user.id,
                    &call_id,
                    &request.name,
                    request.arguments.unwrap_or_default(),
                    header(CHOICE).as_deref(),
                )
                .await?
                .ok_or(Error::OutOfScope)?
                .into());
        }

        let user = user.id;

        let Some(call_id) = call_id else {
            return self
                .tool_router
                .call(ToolCallContext::new(self, request, context))
                .await;
        };

        let call = ToolCall {
            user_id: user,
            id: call_id,
            tool: request.name.to_string(),
            arguments: request.arguments.clone().unwrap_or_default(),
        };

        match self.calls.find(&call).await {
            Ok(Some(Kept {
                same_call: true,
                response: Some(domain::Response::Finished(result)),
            })) => return Ok(result.into()),
            Ok(_) => {}
            Err(error) => tracing::warn!(%error, "a stored tool result could not be read"),
        }

        let response = self
            .tool_router
            .call(ToolCallContext::new(self, request, context))
            .await?;

        if let CallToolResponse::Complete(result) = &response
            && result.is_error != Some(true)
            && let Err(error) = async {
                self.calls.delete_older_than(user, CALLS_KEPT_FOR).await?;

                self.calls
                    .insert(&call, Some(&domain::Response::Finished(result.clone())))
                    .await
            }
            .await
        {
            tracing::warn!(%error, "a tool result could not be stored");
        }

        Ok(response)
    }
}

#[derive(Clone, FromRef)]
struct Gate {
    keycloak: Arc<Keycloak>,
    run_grants: RunGrantRepository,
    run_max_age: Duration,
}

async fn authenticated(
    State(gate): State<Gate>,
    user: User,
    mut request: Request,
    next: Next,
) -> Result<Response, Refusal> {
    let run = request
        .headers()
        .get(RUN_ID)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| Uuid::parse_str(value).ok())
        .ok_or(Refusal::NoRun)?;

    match gate
        .run_grants
        .find_active(run, user.id, gate.run_max_age)
        .await?
    {
        Some(true) => {}
        Some(false) => return Err(Refusal::Ended),
        None => return Err(Refusal::NoRun),
    }

    request.extensions_mut().insert(user);

    Ok(next.run(request).await)
}

pub(crate) fn router(
    state: &AppState,
    config: config::Mcp,
    run_max_age: Duration,
    tasks: TaskTracker,
) -> anyhow::Result<Router<AppState>> {
    let mut tool_router = Mcp::tool_router() + Mcp::schedule_tools();

    if let Some(count) = tool_router
        .map
        .get_mut("web_search")
        .and_then(|route| Arc::make_mut(&mut route.attr.input_schema).get_mut("properties"))
        .and_then(|properties| properties.get_mut("count"))
    {
        count["minimum"] = 1.into();
        count["maximum"] = state.search.config.max_results.into();
    }

    let gate = Gate {
        keycloak: Arc::new(
            state
                .keycloak
                .with_audience(&config.audience)
                .context("failed to build the Keycloak client of the MCP server")?,
        ),
        run_grants: RunGrantRepository::new(state.pool.clone()),
        run_max_age,
    };

    let mcp = Mcp {
        search: Arc::clone(&state.search),
        schedules: state.schedules.clone(),
        connected: state.connected.clone(),
        calls: ToolCallRepository::new(state.pool.clone()),
        tool_router,
        tasks,
    };

    let service = StreamableHttpService::new(
        move || Ok(mcp.clone()),
        Arc::new(NeverSessionManager::default()),
        StreamableHttpServerConfig::default()
            .with_legacy_session_mode(false)
            .with_json_response(true)
            .with_allowed_hosts(config.allowed_hosts),
    );

    Ok(Router::new()
        .route_service("/api/mcp", service)
        .route("/api/uploads/{hash}", get(uploads::read_upload))
        .route_layer(middleware::from_fn_with_state(gate, authenticated)))
}
