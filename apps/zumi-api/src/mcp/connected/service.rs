use std::{
    collections::{BTreeMap, HashMap, HashSet},
    sync::{Arc, Mutex, PoisonError},
    time::Instant,
};

use futures_util::future::join_all;
use rmcp::{
    ClientLifecycleMode, ClientServiceExt, Peer, RoleClient,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, ClientCapabilities, ClientConfig,
        ContentBlock, ElicitationCapability, FormElicitationCapability, Implementation, JsonObject,
        ProtocolVersion, Tool, ToolAnnotations,
    },
    service::{ClientInitializeError, ServiceError},
    transport::{
        StreamableHttpClientTransport, streamable_http_client::StreamableHttpClientTransportConfig,
    },
};
use secrecy::ExposeSecret;
use serde_json::json;
use sqlx::PgPool;
use tokio::{join, time};
use uuid::Uuid;

use crate::{
    config,
    connections::{self, Connections},
    marketplace::{self, Connected, Marketplace, Offered},
    mcp::{
        domain::{CALLS_KEPT_FOR, Kept, Response, ToolCall},
        repository::ToolCallRepository,
    },
    tls,
};

use super::{
    domain::{Pending, asked, formatted, narrowed, problem, readable, reconnect, unknown, writes},
    error::{Failure, NOT_RUN},
};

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
    pub(crate) marketplace: Marketplace,
    connections: Connections,
    limits: Arc<config::Connections>,
    hindsight: Arc<config::HindsightServer>,
    http: reqwest::Client,
    calls: ToolCallRepository,
    listed: Arc<Mutex<HashMap<String, (Instant, Listed)>>>,
    failed: Arc<Mutex<HashMap<(Uuid, String), Instant>>>,
    banks: Arc<Mutex<HashSet<Uuid>>>,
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

impl ConnectedTools {
    pub(crate) fn new(
        marketplace: Marketplace,
        connections: Connections,
        limits: config::Connections,
        hindsight: config::HindsightServer,
        pool: PgPool,
    ) -> Self {
        tls::install_provider();

        Self {
            marketplace,
            connections,
            limits: Arc::new(limits),
            hindsight: Arc::new(hindsight),
            http: reqwest::Client::new(),
            calls: ToolCallRepository::new(pool),
            listed: Arc::default(),
            failed: Arc::default(),
            banks: Arc::default(),
        }
    }

    async fn ask<T, F: Future<Output = Result<T, ServiceError>>>(
        &self,
        user: Uuid,
        server: &Connected,
        ask: impl Fn(Peer<RoleClient>) -> F,
    ) -> Result<T, Failure> {
        if server.provider == HINDSIGHT {
            return time::timeout(
                self.limits.timeout,
                attempt(server, self.hindsight.api_key.expose_secret(), &ask),
            )
            .await?;
        }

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

    fn memory(&self, user: Uuid) -> Option<Connected> {
        Some(Connected {
            id: HINDSIGHT.to_owned(),
            url: self.hindsight.url.join(&format!("mcp/{user}/")).ok()?,
            provider: HINDSIGHT.to_owned(),
            tools: BTreeMap::new(),
            reconnect_needed: false,
        })
    }

    async fn memory_tools(&self, user: Uuid) -> Vec<Tool> {
        let Some(server) = self.memory(user) else {
            return Vec::new();
        };

        self.server_tools(user, &server)
            .await
            .iter()
            .map(|tool| {
                let mut tool = tool.clone();
                tool.name = format!("{HINDSIGHT_TOOL}{}", tool.name).into();
                tool
            })
            .collect()
    }

    pub(crate) async fn tools(&self, user: Uuid) -> Vec<Tool> {
        let servers = match self.marketplace.connected(user).await {
            Ok(servers) => servers,
            Err(error) => {
                tracing::warn!(%error, "the user's connected items could not be read");
                Vec::new()
            }
        };

        let connected = join_all(servers.iter().map(|server| async move {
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
        }));

        let (connected, memory) = join!(connected, self.memory_tools(user));

        [connected.concat(), memory].concat()
    }

    async fn begin(
        &self,
        call: &ToolCall,
        writes: bool,
        choice: Option<&str>,
    ) -> Result<Begun, sqlx::Error> {
        if writes {
            self.calls
                .delete_older_than(call.user_id, CALLS_KEPT_FOR)
                .await?;

            if self.calls.insert(call, None).await? {
                return Ok(Begun::Run(None));
            }
        }

        let Some(Kept {
            same_call,
            response,
        }) = self.calls.find(call).await?
        else {
            return Ok(Begun::Run(None));
        };

        if !same_call {
            return Ok(Begun::OtherCall);
        }

        match response {
            Some(Response::Finished(result)) => Ok(Begun::Finished(result)),
            Some(Response::Asked(pending)) => {
                let asked = Response::Asked(pending.clone());

                if !choice.is_some_and(|choice| pending.offers(choice)) {
                    Ok(Begun::Asked(pending))
                } else if self.calls.update(call, None, Some(&asked)).await? {
                    Ok(Begun::Run(Some(pending)))
                } else {
                    Ok(Begun::Unknown)
                }
            }
            None if writes => Ok(Begun::Unknown),
            None => Ok(Begun::Run(None)),
        }
    }

    async fn keep_asked(&self, call: &ToolCall, pending: Pending) -> Result<(), sqlx::Error> {
        let response = Response::Asked(pending);

        self.calls
            .delete_older_than(call.user_id, CALLS_KEPT_FOR)
            .await?;

        if !self.calls.insert(call, Some(&response)).await? {
            self.calls.update(call, Some(&response), None).await?;
        }

        Ok(())
    }

    async fn run(
        &self,
        server: &Connected,
        item: &str,
        tool: &Offered,
        call: &ToolCall,
        answered: Option<(&Pending, &str)>,
    ) -> Result<CallToolResult, sqlx::Error> {
        let mut request = CallToolRequestParams::new(tool.name.clone());
        request.arguments = Some(formatted(call.arguments.clone(), tool.write.as_ref()));

        if let Some((pending, choice)) = answered {
            request.input_responses = Some(pending.answered(choice));
            request.request_state.clone_from(&pending.state);
        }

        let answer = self
            .ask(call.user_id, server, |peer| {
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
                        let result = asked(&server.provider, &pending);
                        self.keep_asked(call, pending).await?;
                        return Ok(result);
                    }

                    problem(format!(
                        "{item} asked the user something Zumi can't show, so this wasn't done."
                    ))
                };

                self.calls
                    .update(call, Some(&Response::Finished(result.clone())), None)
                    .await?;

                return Ok(result);
            }
            Ok(_) => return Ok(unknown(item)),
            Err(Failure::Access(connections::Error::ReconnectNeeded)) => {
                self.calls.delete(call).await?;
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

                self.calls.delete(call).await?;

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
            self.calls
                .update(call, Some(&Response::Finished(result.clone())), None)
                .await
                .map(|_| ())
        } else {
            self.calls.delete(call).await
        };

        if let Err(error) = kept {
            tracing::warn!(%error, "a connected tool's result could not be stored");
        }

        Ok(result)
    }

    async fn open_bank(&self, user: Uuid) -> Result<(), reqwest::Error> {
        self.http
            .put(format!(
                "{}/v1/default/banks/{user}",
                self.hindsight.url.as_str().trim_end_matches('/')
            ))
            .bearer_auth(self.hindsight.api_key.expose_secret())
            .timeout(self.hindsight.timeout)
            .json(&json!({ "retain_mission": RETAIN_MISSION }))
            .send()
            .await?
            .error_for_status()?;

        Ok(())
    }

    async fn remember(
        &self,
        user: Uuid,
        tool: String,
        mut request: CallToolRequestParams,
    ) -> CallToolResponse {
        let Some(server) = self.memory(user) else {
            return problem("Memory didn't answer. Try again later.".to_owned());
        };

        let opened = self
            .banks
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .contains(&user);

        if !opened {
            match self.open_bank(user).await {
                Ok(()) => {
                    self.banks
                        .lock()
                        .unwrap_or_else(PoisonError::into_inner)
                        .insert(user);
                }
                Err(error) => tracing::warn!(%error, "the user's memory bank got no mission"),
            }
        }

        request.name = tool.into();

        let answer = time::timeout(
            self.hindsight.timeout,
            attempt(&server, self.hindsight.api_key.expose_secret(), |peer| {
                let request = request.clone();
                async move { peer.call_tool_once(request).await }
            }),
        )
        .await;

        match answer.unwrap_or_else(|elapsed| Err(elapsed.into())) {
            Ok(response) => response,
            Err(Failure::Ask(ServiceError::McpError(error))) => problem(error.message.into_owned()),
            Err(error) => {
                tracing::warn!(error = error.reason(), "a memory tool failed");

                problem("Memory didn't answer. Try again later.".to_owned())
            }
        }
    }

    pub(crate) async fn call(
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

        let call = ToolCall {
            user_id: user,
            id: id.to_owned(),
            tool: name.to_owned(),
            arguments,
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
