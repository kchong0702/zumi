mod error;
mod schedules;

use std::{sync::Arc, time::Duration};

use anyhow::Context;
use axum::{
    Router,
    extract::{FromRef, Request, State},
    http::request::Parts,
    middleware::{self, Next},
    response::Response,
};
use keycloak_auth::{Keycloak, User};
use rmcp::{
    ErrorData, RoleServer, ServerHandler,
    handler::server::{router::tool::ToolRouter, tool::ToolCallContext, wrapper::Parameters},
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock,
        GetSkillRequestParams, GetSkillResult, Implementation, ListResourcesResult,
        ListSkillsResult, PaginatedRequestParams, ReadResourceRequestParams, ReadResourceResponse,
        ReadResourceResult, Resource, ResourceContents, ServerCapabilities, ServerConfig,
    },
    service::RequestContext,
    tool, tool_handler, tool_router,
    transport::streamable_http_server::{
        StreamableHttpServerConfig, StreamableHttpService, session::never::NeverSessionManager,
    },
};
use schemars::JsonSchema;
use serde::Deserialize;
use sqlx::{PgPool, types::Json};
use tokio_util::task::TaskTracker;
use uuid::Uuid;

use crate::{
    auth, config, marketplace::Marketplace, schedules::Schedules, search::Search, state::AppState,
};

use error::{Error, Refusal};

pub const TOOL_CALL_ID: &str = "idempotency-key";

pub const RUN_ID: &str = "run-id";

const TOOL_SCOPES: [(&str, &str); 5] = [
    ("web_search", "search"),
    ("create_schedule", "schedule"),
    ("list_schedules", "schedule"),
    ("update_schedule", "schedule"),
    ("delete_schedule", "schedule"),
];

#[derive(Deserialize, JsonSchema)]
struct WebSearchArgs {
    /// What to search for
    query: String,
    /// How many results to return; leave it out for the default
    count: Option<i64>,
}

#[derive(Clone)]
struct Mcp {
    search: Arc<Search>,
    schedules: Schedules,
    marketplace: Marketplace,
    pool: PgPool,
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
                let failures = failures
                    .iter()
                    .map(|(provider, failure)| format!("{}: {failure}", provider.name()))
                    .collect::<Vec<_>>()
                    .join("; ");

                Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                    "Search failed. {failures}"
                ))]))
            }
        }
    }
}

fn user_of(context: &RequestContext<RoleServer>) -> Result<Uuid, Error> {
    context
        .extensions
        .get::<Parts>()
        .and_then(|parts| parts.extensions.get::<User>())
        .map(|user| user.id)
        .ok_or(Error::NoUser)
}

#[tool_handler(router = self.tool_router)]
#[expect(
    clippy::unused_async_trait_impl,
    reason = "tool_handler generates list_tools as an async fn"
)]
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

    async fn list_skills(
        &self,
        _: Option<PaginatedRequestParams>,
        context: RequestContext<RoleServer>,
    ) -> Result<ListSkillsResult, ErrorData> {
        Ok(ListSkillsResult::with_all_items(
            self.marketplace.skills(user_of(&context)?).await?,
        ))
    }

    async fn get_skill(
        &self,
        request: GetSkillRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<GetSkillResult, ErrorData> {
        self.marketplace
            .skills(user_of(&context)?)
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
            self.marketplace
                .skills(user_of(&context)?)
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
            .marketplace
            .skill_text(user_of(&context)?, &request.uri)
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
        let parts = context.extensions.get::<Parts>();

        let user = parts
            .and_then(|parts| parts.extensions.get::<User>())
            .ok_or(Error::NoUser)?;

        if !TOOL_SCOPES.iter().any(|(tool, scope)| {
            request.name == *tool && user.scopes.iter().any(|granted| granted == scope)
        }) {
            return Err(Error::OutOfScope.into());
        }

        let user = user.id;

        let call_id = parts
            .and_then(|parts| parts.headers.get(TOOL_CALL_ID))
            .and_then(|value| value.to_str().ok())
            .filter(|id| !id.is_empty())
            .map(str::to_owned);

        let Some(call_id) = call_id else {
            return self
                .tool_router
                .call(ToolCallContext::new(self, request, context))
                .await;
        };

        let tool = request.name.to_string();
        let arguments = Json(request.arguments.clone());

        let stored = sqlx::query_scalar!(
            r#"
                SELECT result AS "result: Json<CallToolResult>" FROM tool_results
                WHERE user_id = $1 AND tool_call_id = $2 AND tool = $3 AND arguments = $4
            "#,
            user,
            &call_id,
            &tool,
            &arguments as _
        )
        .fetch_optional(&self.pool)
        .await;

        match stored {
            Ok(Some(Json(result))) => return Ok(result.into()),
            Ok(None) => {}
            Err(error) => tracing::warn!(%error, "a stored tool result could not be read"),
        }

        let response = self
            .tool_router
            .call(ToolCallContext::new(self, request, context))
            .await?;

        if let CallToolResponse::Complete(result) = &response
            && result.is_error != Some(true)
            && let Err(error) = sqlx::query!(
                "INSERT INTO tool_results (user_id, tool_call_id, tool, arguments, result) \
                 VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING",
                user,
                &call_id,
                tool,
                arguments as _,
                Json(result) as _
            )
            .execute(&self.pool)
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
    pool: PgPool,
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

    match auth::run_active(&gate.pool, run, user.id, gate.run_max_age).await? {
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
        pool: state.pool.clone(),
        run_max_age,
    };

    let mcp = Mcp {
        search: Arc::clone(&state.search),
        schedules: state.schedules.clone(),
        marketplace: state.marketplace.clone(),
        pool: state.pool.clone(),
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
        .route_layer(middleware::from_fn_with_state(gate, authenticated)))
}
