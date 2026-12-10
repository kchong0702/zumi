mod error;

use std::sync::Arc;

use axum::{
    Router,
    extract::Request,
    http::request::Parts,
    middleware::{self, Next},
    response::Response,
};
use keycloak_auth::{Keycloak, User};
use rmcp::{
    ErrorData, RoleServer, ServerHandler,
    handler::server::{router::tool::ToolRouter, tool::ToolCallContext, wrapper::Parameters},
    model::{CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock},
    service::RequestContext,
    tool, tool_handler, tool_router,
    transport::streamable_http_server::{
        StreamableHttpServerConfig, StreamableHttpService, session::never::NeverSessionManager,
    },
};
use schemars::JsonSchema;
use serde::Deserialize;
use sqlx::{PgPool, types::Json};

use crate::{config, search::Search};

use error::Error;

/// The header that carries the caller's id for a tool call, so a repeated call returns the
/// stored result.
pub const TOOL_CALL_ID: &str = "idempotency-key";

#[derive(Deserialize, JsonSchema)]
struct WebSearchArgs {
    /// What to search for
    query: String,
    /// How many results to return; leave it out for the default
    count: Option<i64>,
}

#[derive(Clone)]
struct Hub {
    search: Arc<Search>,
    pool: PgPool,
    max_tool_call_id_bytes: usize,
    tool_router: ToolRouter<Self>,
}

#[tool_router]
impl Hub {
    /// Searches the web. Each result has a title, a URL and either the page's text or a snippet,
    /// and the answer names the provider that found them.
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

#[tool_handler(router = self.tool_router)]
#[expect(
    clippy::unused_async_trait_impl,
    reason = "tool_handler generates list_tools as an async fn"
)]
impl ServerHandler for Hub {
    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let parts = context.extensions.get::<Parts>();
        let user = parts
            .and_then(|parts| parts.extensions.get::<User>())
            .map(|user| user.id)
            .ok_or(Error::NoUser)?;
        let call_id = parts
            .and_then(|parts| parts.headers.get(TOOL_CALL_ID))
            .and_then(|value| value.to_str().ok())
            .filter(|id| (1..=self.max_tool_call_id_bytes).contains(&id.len()))
            .map(str::to_owned);
        let Some(call_id) = call_id else {
            return self
                .tool_router
                .call(ToolCallContext::new(self, request, context))
                .await;
        };
        let tool = request.name.to_string();
        let arguments = Json(request.arguments.clone());
        let stored = sqlx::query_scalar(
            "SELECT result FROM tool_results \
             WHERE user_id = $1 AND tool_call_id = $2 AND tool = $3 AND arguments = $4",
        )
        .bind(user)
        .bind(&call_id)
        .bind(&tool)
        .bind(&arguments)
        .fetch_optional(&self.pool)
        .await;
        match stored {
            Ok(Some(Json::<CallToolResult>(result))) => return Ok(result.into()),
            Ok(None) => {}
            Err(error) => tracing::warn!(%error, "a stored tool result could not be read"),
        }
        let response = self
            .tool_router
            .call(ToolCallContext::new(self, request, context))
            .await?;
        if let CallToolResponse::Complete(result) = &response
            && result.is_error != Some(true)
            && let Err(error) = sqlx::query(
                "INSERT INTO tool_results (user_id, tool_call_id, tool, arguments, result) \
                 VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING",
            )
            .bind(user)
            .bind(&call_id)
            .bind(tool)
            .bind(arguments)
            .bind(Json(result))
            .execute(&self.pool)
            .await
        {
            tracing::warn!(%error, "a tool result could not be stored");
        }
        Ok(response)
    }
}

async fn authenticated(user: User, mut request: Request, next: Next) -> Response {
    request.extensions_mut().insert(user);
    next.run(request).await
}

pub(crate) fn router(
    keycloak: Arc<Keycloak>,
    pool: PgPool,
    search: Search,
    config: config::Hub,
) -> Router {
    let mut tool_router = Hub::tool_router();
    if let Some(count) = tool_router
        .map
        .get_mut("web_search")
        .and_then(|route| Arc::make_mut(&mut route.attr.input_schema).get_mut("properties"))
        .and_then(|properties| properties.get_mut("count"))
    {
        count["minimum"] = 1.into();
        count["maximum"] = search.config.max_results.into();
    }
    let hub = Hub {
        search: Arc::new(search),
        pool,
        max_tool_call_id_bytes: config.max_tool_call_id_bytes,
        tool_router,
    };
    let service = StreamableHttpService::new(
        move || Ok(hub.clone()),
        Arc::new(NeverSessionManager::default()),
        StreamableHttpServerConfig::default()
            .with_legacy_session_mode(false)
            .with_json_response(true)
            .with_allowed_hosts(config.allowed_hosts),
    );
    Router::new()
        .route_service("/api/mcp", service)
        .route_layer(middleware::from_fn_with_state(keycloak, authenticated))
}
