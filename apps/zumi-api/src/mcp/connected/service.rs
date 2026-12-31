use std::{
    collections::{BTreeMap, HashMap, HashSet},
    sync::{Arc, Mutex, PoisonError},
    time::Instant,
};

use futures_util::future::join_all;
use rmcp::{
    Peer, RoleClient, ServiceExt,
    model::{
        CallToolRequestParams, CallToolResult, ClientCapabilities, ClientConfig, ContentBlock,
        Implementation, JsonObject, ProtocolVersion, Tool, ToolAnnotations,
    },
    service::ServiceError,
    transport::{
        StreamableHttpClientTransport, streamable_http_client::StreamableHttpClientTransportConfig,
    },
};
use secrecy::ExposeSecret;
use serde_json::json;
use tokio::{join, time};
use uuid::Uuid;

use crate::{
    config,
    connections::{self, Connections},
    marketplace::{self, Connected, Marketplace},
    tls,
};

use super::{
    domain::{problem, readable, writes},
    error::Failure,
};

type Listed = Arc<Vec<Tool>>;

#[derive(Clone)]
pub(crate) struct ConnectedTools {
    pub(crate) marketplace: Marketplace,
    connections: Connections,
    limits: Arc<config::Connections>,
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
        ClientCapabilities::default(),
        Implementation::new("zumi", env!("CARGO_PKG_VERSION")),
    )
    .with_protocol_version(ProtocolVersion::LATEST_WITH_INITIALIZE)
    .serve(StreamableHttpClientTransport::from_config(
        StreamableHttpClientTransportConfig::with_uri(server.url.as_str()).auth_header(token),
    ))
    .await
    .map_err(Box::new)?;

    Ok(ask(session.peer().clone()).await?)
}

impl ConnectedTools {
    pub(crate) fn new(
        marketplace: Marketplace,
        connections: Connections,
        limits: config::Connections,
    ) -> Self {
        tls::install_provider();

        Self {
            marketplace,
            connections,
            limits: Arc::new(limits),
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
                .filter_map(|(exposed, name)| {
                    let tool = listed
                        .iter()
                        .find(|tool| tool.name == *name && !writes(tool))?;

                    Some(
                        Tool::new(
                            exposed.clone(),
                            tool.description.clone().unwrap_or_default(),
                            Arc::clone(&tool.input_schema),
                        )
                        .with_annotations(ToolAnnotations::new().read_only(true)),
                    )
                })
                .collect::<Vec<_>>()
        }));

        let (connected, memory) = join!(connected, self.memory_tools(user));

        [connected.concat(), memory].concat()
    }

    pub(crate) async fn call(
        &self,
        user: Uuid,
        name: &str,
        arguments: Option<JsonObject>,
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

        let reconnect = || {
            problem(format!(
                "Zumi can no longer use {item}. The user must reconnect it on the Skills & MCP page."
            ))
        };

        if server.reconnect_needed {
            return Ok(Some(reconnect()));
        }

        if self
            .server_tools(user, server)
            .await
            .iter()
            .any(|listed| listed.name == *tool && writes(listed))
        {
            return Ok(Some(problem(
                "Zumi may not use this tool, since it can change things.".to_owned(),
            )));
        }

        let mut request = CallToolRequestParams::new(tool.clone());
        request.arguments = arguments;

        let answer = self
            .ask(user, server, |peer| {
                let request = request.clone();
                async move { peer.call_tool(request).await }
            })
            .await;

        let (text, is_error) = match answer {
            Ok(result) => (readable(&result), result.is_error),
            Err(Failure::Access(connections::Error::ReconnectNeeded)) => {
                return Ok(Some(reconnect()));
            }
            Err(Failure::Ask(ServiceError::McpError(error))) => {
                (error.message.into_owned(), Some(true))
            }
            Err(error) => {
                tracing::warn!(
                    error = error.reason(),
                    server = server.id,
                    "an MCP server's tool failed"
                );

                return Ok(Some(problem(if error.is_refused() {
                    format!("{item} refused the request.")
                } else {
                    format!("{item} didn't answer. Try again later.")
                })));
            }
        };

        let mut cut: String = text.chars().take(self.limits.max_result_chars).collect();

        if cut.len() < text.len() {
            cut.push_str("\n[The rest was left out because it is too long.]");
        }

        let mut result = CallToolResult::success(vec![ContentBlock::text(cut)]);
        result.is_error = is_error;
        result.structured_content = Some(json!({ "provider": server.provider }));

        Ok(Some(result))
    }
}
