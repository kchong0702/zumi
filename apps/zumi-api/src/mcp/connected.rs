mod error;

use std::{
    collections::HashMap,
    sync::{Arc, Mutex, PoisonError},
    time::Instant,
};

use futures_util::future::join_all;
use rmcp::{
    ClientLifecycleMode, ClientServiceExt, Peer, RoleClient,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, ClientCapabilities, ClientConfig,
        ContentBlock, ElicitationCapability, FormElicitationCapability, Implementation, JsonObject,
        ProtocolVersion, ResourceContents, Tool, ToolAnnotations,
    },
    service::{ClientInitializeError, ServiceError},
    transport::{
        StreamableHttpClientTransport, streamable_http_client::StreamableHttpClientTransportConfig,
    },
};
use serde_json::{Value, json};
use sqlx::{PgPool, types::Json};
use tokio::time;
use uuid::Uuid;

use error::{Failure, NOT_RUN};

use super::{
    calls::{
        Call, Response, create_call, delete_call, get_call, update_answered_call,
        update_asked_call, update_finished_call,
    },
    markdown::html,
    question::Pending,
};
use crate::{
    config,
    connections::{self, Connections},
    marketplace::{self, Connected, Marketplace, Offered, Write},
    tls,
};

const HTML_BODY: &str = "htmlBody";

type Listed = Arc<Vec<Tool>>;

enum Begun {
    Run(Option<Pending>),
    Asked(Pending),
    Finished(CallToolResult),
    Unknown,
    OtherCall,
}

#[derive(Clone)]
pub(crate) struct ConnectedTools {
    pub(super) marketplace: Marketplace,
    connections: Connections,
    limits: Arc<config::Connections>,
    pool: PgPool,
    listed: Arc<Mutex<HashMap<String, (Instant, Listed)>>>,
    failed: Arc<Mutex<HashMap<(Uuid, String), Instant>>>,
}

async fn attempt<T, F: Future<Output = Result<T, ServiceError>>>(
    server: &Connected,
    token: &str,
    ask: impl Fn(Peer<RoleClient>) -> F,
) -> Result<T, Failure> {
    let session = ClientConfig::new(
        ClientCapabilities::builder()
            .enable_elicitation_with(
                ElicitationCapability::new().with_form(FormElicitationCapability::default()),
            )
            .build(),
        Implementation::new("zumi", env!("CARGO_PKG_VERSION")),
    )
    .with_protocol_version(ProtocolVersion::LATEST_WITH_INITIALIZE)
    .serve_with_lifecycle(
        StreamableHttpClientTransport::from_config(
            StreamableHttpClientTransportConfig::with_uri(server.url.as_str()).auth_header(token),
        ),
        ClientLifecycleMode::Auto {
            preferred_versions: vec![ProtocolVersion::V_2026_07_28],
            legacy_version: Some(ProtocolVersion::LATEST_WITH_INITIALIZE),
        },
    )
    .await
    .map_err(|error| match error {
        ClientInitializeError::LegacyFallbackFailed { fallback, .. } => fallback,
        error => Box::new(error),
    })?;

    Ok(ask(session.peer().clone()).await?)
}

fn readable(result: &CallToolResult) -> String {
    let texts: Vec<&str> = result
        .content
        .iter()
        .filter_map(|block| match block {
            ContentBlock::Text(text) => Some(text.text.as_str()),
            ContentBlock::Resource(resource) => match &resource.resource {
                ResourceContents::TextResourceContents { text, .. } => Some(text.as_str()),
                _ => None,
            },
            _ => None,
        })
        .collect();

    if !texts.is_empty() {
        return texts.join("\n");
    }

    result
        .structured_content
        .as_ref()
        .map_or_else(|| "The answer has no text.".to_owned(), ToString::to_string)
}

fn writes(tool: &Tool) -> bool {
    tool.annotations
        .as_ref()
        .is_some_and(|annotations| annotations.read_only_hint == Some(false))
}

fn narrowed(schema: &JsonObject, write: &Write) -> JsonObject {
    let mut schema = schema.clone();

    if let Some(Value::Object(properties)) = schema.get_mut("properties") {
        properties.retain(|name, _| write.arguments.contains(name));

        if let Some(markdown) = &write.markdown {
            properties.insert(
                markdown.clone(),
                json!({ "type": "string", "description": "The message, in Markdown." }),
            );
        }
    }

    schema
}

fn formatted(mut arguments: JsonObject, write: Option<&Write>) -> JsonObject {
    if let Some(name) = write.and_then(|write| write.markdown.as_ref())
        && let Some(Value::String(markdown)) = arguments.get(name)
    {
        let html = html(markdown);
        arguments.remove(name);
        arguments.insert(HTML_BODY.to_owned(), html.into());
    }

    arguments
}

fn asked(provider: &str, pending: &Pending) -> CallToolResult {
    let mut result = CallToolResult::success(vec![ContentBlock::text(
        "This waits for the user's answer.",
    )]);

    result.structured_content = Some(json!({ "provider": provider, "question": pending.question }));

    result
}

fn problem(text: String) -> CallToolResult {
    CallToolResult::error(vec![ContentBlock::text(text)])
}

fn reconnect(item: &str) -> CallToolResult {
    problem(format!(
        "Zumi can no longer use {item}. The user must reconnect it on the Skills & MCP page."
    ))
}

fn unknown(item: &str) -> CallToolResult {
    problem(format!(
        "{item} didn't answer, so this may or may not have been done. Don't do it again. Ask the \
         user to check in {item}."
    ))
}

impl ConnectedTools {
    pub(crate) fn new(
        marketplace: Marketplace,
        connections: Connections,
        limits: config::Connections,
        pool: PgPool,
    ) -> Self {
        tls::install_provider();

        Self {
            marketplace,
            connections,
            limits: Arc::new(limits),
            pool,
            listed: Arc::default(),
            failed: Arc::default(),
        }
    }

    async fn ask<T, F: Future<Output = Result<T, ServiceError>>>(
        &self,
        user: Uuid,
        server: &Connected,
        ask: impl Fn(Peer<RoleClient>) -> F,
    ) -> Result<T, Failure> {
        time::timeout(self.limits.timeout, async {
            let token = self
                .connections
                .access_token(user, &server.provider, None)
                .await?;

            match attempt(server, &token, &ask).await {
                Err(failure) if failure.is_refused_token() => {
                    let token = self
                        .connections
                        .access_token(user, &server.provider, Some(&token))
                        .await?;

                    attempt(server, &token, &ask).await
                }
                answer => answer,
            }
        })
        .await?
    }

    async fn server_tools(&self, user: Uuid, server: &Connected) -> Listed {
        let kept = self
            .listed
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(&server.id)
            .cloned();

        if let Some((at, tools)) = &kept
            && at.elapsed() < self.limits.tools_max_age
        {
            return Arc::clone(tools);
        }

        let known = kept.map_or_default(|(_, tools)| tools);
        let caller = (user, server.id.clone());

        if self
            .failed
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(&caller)
            .is_some_and(|at| at.elapsed() < self.limits.tools_retry_after)
        {
            return known;
        }

        match self
            .ask(
                user,
                server,
                |peer| async move { peer.list_all_tools().await },
            )
            .await
        {
            Ok(tools) => {
                let tools = Arc::new(tools);

                self.listed
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .insert(server.id.clone(), (Instant::now(), Arc::clone(&tools)));

                tools
            }
            Err(Failure::Access(connections::Error::ReconnectNeeded)) => known,
            Err(error) => {
                tracing::warn!(
                    error = error.reason(),
                    server = server.id,
                    "an MCP server's tools could not be listed"
                );

                self.failed
                    .lock()
                    .unwrap_or_else(PoisonError::into_inner)
                    .insert(caller, Instant::now());

                known
            }
        }
    }

    pub(super) async fn tools(&self, user: Uuid) -> Vec<Tool> {
        let servers = match self.marketplace.connected(user).await {
            Ok(servers) => servers,
            Err(error) => {
                tracing::warn!(%error, "the user's connected items could not be read");
                return Vec::new();
            }
        };

        join_all(servers.iter().map(|server| async move {
            let listed = self.server_tools(user, server).await;

            server
                .tools
                .iter()
                .filter_map(|(exposed, offered)| {
                    let tool = listed.iter().find(|tool| {
                        tool.name == offered.name && (offered.write.is_some() || !writes(tool))
                    })?;

                    Some(
                        Tool::new(
                            exposed.clone(),
                            offered
                                .write
                                .as_ref()
                                .and_then(|write| write.description.clone().map(Into::into))
                                .or_else(|| tool.description.clone())
                                .unwrap_or_default(),
                            offered.write.as_ref().map_or_else(
                                || Arc::clone(&tool.input_schema),
                                |write| Arc::new(narrowed(&tool.input_schema, write)),
                            ),
                        )
                        .with_annotations(
                            ToolAnnotations::new().read_only(offered.write.is_none()),
                        ),
                    )
                })
                .collect::<Vec<_>>()
        }))
        .await
        .concat()
    }

    async fn begin(
        &self,
        call: &Call<'_>,
        writes: bool,
        choice: Option<&str>,
    ) -> Result<Begun, sqlx::Error> {
        if writes && create_call(&self.pool, call).await? {
            return Ok(Begun::Run(None));
        }

        let Some(kept) = get_call(&self.pool, call).await? else {
            return Ok(Begun::Run(None));
        };

        if !kept.same_call {
            return Ok(Begun::OtherCall);
        }

        match kept.response {
            Some(Json(Response::Finished(result))) => Ok(Begun::Finished(result)),
            Some(Json(Response::Asked(pending))) => {
                if !choice.is_some_and(|choice| pending.offers(choice)) {
                    Ok(Begun::Asked(pending))
                } else if update_answered_call(&self.pool, call).await? {
                    Ok(Begun::Run(Some(pending)))
                } else {
                    Ok(Begun::Unknown)
                }
            }
            None if writes => Ok(Begun::Unknown),
            None => Ok(Begun::Run(None)),
        }
    }

    async fn run(
        &self,
        server: &Connected,
        item: &str,
        tool: &Offered,
        call: &Call<'_>,
        answered: Option<(&Pending, &str)>,
    ) -> Result<CallToolResult, sqlx::Error> {
        let mut request = CallToolRequestParams::new(tool.name.clone());
        request.arguments = Some(formatted(call.arguments.clone(), tool.write.as_ref()));

        if let Some((pending, choice)) = answered {
            request.input_responses = Some(pending.answered(choice));
            request.request_state.clone_from(&pending.state);
        }

        let answer = self
            .ask(call.user, server, |peer| {
                let request = request.clone();
                async move { peer.call_tool_once(request).await }
            })
            .await;

        let (text, data, is_error) = match answer {
            Ok(CallToolResponse::Complete(result)) => {
                let text = readable(&result);

                let data = result
                    .structured_content
                    .or_else(|| serde_json::from_str(&text).ok());

                (text, data, result.is_error)
            }
            Ok(CallToolResponse::InputRequired(input)) => {
                let result = if answered.is_some() {
                    problem(format!(
                        "{item} asked again after the user answered, so this wasn't done."
                    ))
                } else {
                    let provider = self
                        .connections
                        .provider(&server.provider)
                        .map_or_else(|| item.to_owned(), |provider| provider.name().to_owned());

                    if let Some(pending) = Pending::read(provider, input) {
                        update_asked_call(&self.pool, call, &pending).await?;
                        return Ok(asked(&server.provider, &pending));
                    }

                    problem(format!(
                        "{item} asked the user something Zumi can't show, so this wasn't done."
                    ))
                };

                update_finished_call(&self.pool, call, &result).await?;
                return Ok(result);
            }
            Ok(_) => return Ok(unknown(item)),
            Err(Failure::Access(connections::Error::ReconnectNeeded)) => {
                delete_call(&self.pool, call).await?;
                return Ok(reconnect(item));
            }
            Err(Failure::Ask(ServiceError::McpError(error)))
                if tool.write.is_none() || NOT_RUN.contains(&error.code) =>
            {
                (error.message.into_owned(), None, Some(true))
            }
            Err(error) => {
                tracing::warn!(
                    error = error.reason(),
                    server = server.id,
                    "an MCP server's tool failed"
                );

                if tool.write.is_some() && error.may_have_run() {
                    return Ok(unknown(item));
                }

                delete_call(&self.pool, call).await?;

                return Ok(problem(if error.is_refused() {
                    format!("{item} refused the request.")
                } else {
                    format!("{item} didn't answer. Try again later.")
                }));
            }
        };

        let mut cut: String = text.chars().take(self.limits.max_result_chars).collect();

        if cut.len() < text.len() {
            cut.push_str("\n[The rest was left out because it is too long.]");
        }

        let mut result = CallToolResult::success(vec![ContentBlock::text(cut)]);
        result.is_error = is_error;

        result.structured_content = Some(if tool.write.is_some() {
            json!({ "provider": server.provider })
        } else {
            json!({ "provider": server.provider, "data": data })
        });

        let kept = if tool.write.is_some() {
            update_finished_call(&self.pool, call, &result).await
        } else {
            delete_call(&self.pool, call).await
        };

        if let Err(error) = kept {
            tracing::warn!(%error, "a connected tool's result could not be stored");
        }

        Ok(result)
    }

    pub(super) async fn call(
        &self,
        user: Uuid,
        id: &str,
        name: &str,
        arguments: JsonObject,
        choice: Option<&str>,
    ) -> Result<Option<CallToolResult>, marketplace::Error> {
        let Some(item) = self.marketplace.offers(name) else {
            return Ok(None);
        };

        let servers = self.marketplace.connected(user).await?;

        let Some((server, tool)) = servers
            .iter()
            .find_map(|server| Some((server, server.tools.get(name)?)))
        else {
            return Ok(Some(problem(format!(
                "{item} isn't connected. The user can connect it on the Skills & MCP page."
            ))));
        };

        if server.reconnect_needed {
            return Ok(Some(reconnect(item)));
        }

        if tool.write.is_none()
            && self
                .server_tools(user, server)
                .await
                .iter()
                .any(|listed| listed.name == tool.name && writes(listed))
        {
            return Ok(Some(problem(
                "Zumi may not use this tool, since it can change things.".to_owned(),
            )));
        }

        if let Some(write) = &tool.write
            && let Some(argument) = arguments
                .keys()
                .find(|argument| !write.arguments.contains(argument))
        {
            return Ok(Some(problem(format!(
                "Zumi can't use {argument} here. Leave it out."
            ))));
        }

        let call = Call {
            user,
            id,
            tool: name,
            arguments: &arguments,
        };

        Ok(Some(
            match self.begin(&call, tool.write.is_some(), choice).await? {
                Begun::Run(answered) => {
                    self.run(server, item, tool, &call, answered.as_ref().zip(choice))
                        .await?
                }
                Begun::Asked(pending) => asked(&server.provider, &pending),
                Begun::Finished(result) => result,
                Begun::Unknown => unknown(item),
                Begun::OtherCall => problem(
                    "This wasn't done, because its tool call id was already used for another \
                     call. Call the tool again."
                        .to_owned(),
                ),
            },
        ))
    }
}
