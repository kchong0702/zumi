use std::{sync::Arc, time::Duration};

use axum::{
    body::Bytes,
    extract::ws::{CloseFrame, Message, Utf8Bytes, WebSocket, close_code},
};
use futures_util::{
    SinkExt, StreamExt,
    stream::{SplitSink, SplitStream},
};
use keycloak_auth::{Keycloak, User};
use time::OffsetDateTime;
use tokio::{
    sync::{OwnedSemaphorePermit, Semaphore, broadcast, mpsc},
    time::{Instant, interval_at, sleep_until, timeout},
};
use tokio_util::sync::CancellationToken;
use tracing::{Instrument, info, info_span, warn};
use uuid::Uuid;

use crate::{
    agent_runs::AgentRunRepository,
    config,
    domain::{
        AgentRun, AgentRunId, AgentRunSource, AgentRunStatus, EventId, Input, PlanDecision,
        RunAction,
    },
    relay::{Begin, Relays},
    started_runs::StartedRuns,
    users::{Membership, Users},
};

use super::domain::{ClientMessage, ErrorCode, ServerMessage, deadline};

const UNAUTHORIZED: u16 = 4401;

pub(crate) struct Sockets {
    pub(crate) config: config::WebSocket,
    pub(crate) cancel_timeout: Duration,
    pub(crate) keycloak: Arc<Keycloak>,
    pub(crate) users: Arc<Users>,
    pub(crate) relays: Arc<Relays>,
    pub(crate) runs: AgentRunRepository,
    pub(crate) started_runs: Arc<StartedRuns>,
    pub(crate) unauthenticated: Arc<Semaphore>,
    pub(crate) shutdown: CancellationToken,
}

pub(super) enum Auth {
    Verified(User),
    Pending(OwnedSemaphorePermit),
}

enum Control {
    Send(ServerMessage),
    Close(u16, &'static str),
}

fn close(code: u16, reason: &'static str) -> Message {
    Message::Close(Some(CloseFrame {
        code,
        reason: Utf8Bytes::from_static(reason),
    }))
}

async fn handshake(keycloak: &Keycloak, socket: &mut WebSocket) -> Option<User> {
    let data = loop {
        match socket.recv().await {
            Some(Ok(Message::Text(text))) => break Bytes::from(text),
            Some(Ok(Message::Binary(data))) => break data,
            Some(Ok(Message::Ping(_) | Message::Pong(_))) => {}
            _ => return None,
        }
    };

    let Ok(ClientMessage::Auth { token }) = ClientMessage::parse(&data) else {
        return None;
    };

    keycloak
        .verify(&token)
        .await
        .inspect_err(|error| info!(%error, "refused a socket's auth message"))
        .ok()
}

async fn sent(
    sink: &mut SplitSink<WebSocket, Message>,
    message: Message,
    write_timeout: Duration,
) -> bool {
    matches!(timeout(write_timeout, sink.send(message)).await, Ok(Ok(())))
}

async fn write(
    mut sink: SplitSink<WebSocket, Message>,
    mut events: broadcast::Receiver<Utf8Bytes>,
    mut controls: mpsc::Receiver<Control>,
    config: &config::WebSocket,
    done: &CancellationToken,
) {
    let Some(ready) = ServerMessage::Ready.text() else {
        return;
    };

    if !sent(&mut sink, Message::Text(ready), config.write_timeout).await {
        return;
    }

    let mut ping = interval_at(Instant::now() + config.ping_interval, config.ping_interval);
    loop {
        let (message, last) = tokio::select! {
            biased;
            control = controls.recv() => match control {
                Some(Control::Send(message)) => match message.text() {
                    Some(text) => (Message::Text(text), false),
                    None => continue,
                },
                Some(Control::Close(code, reason)) => (close(code, reason), true),
                None => return,
            },
            () = done.cancelled() => return,
            event = events.recv() => match event {
                Ok(text) => (Message::Text(text), false),
                Err(broadcast::error::RecvError::Lagged(_)) => {
                    (close(close_code::POLICY, "too many messages waiting"), true)
                }
                Err(broadcast::error::RecvError::Closed) => return,
            },
            _ = ping.tick() => (Message::Ping(Bytes::new()), false),
        };

        let written = sent(&mut sink, message, config.write_timeout).await;

        if last || !written {
            return;
        }
    }
}

#[derive(Clone)]
struct Peer {
    sockets: Arc<Sockets>,
    user_id: Uuid,
    control: mpsc::Sender<Control>,
}

impl Peer {
    async fn close(&self, code: u16, reason: &'static str) {
        let _ = self.control.send(Control::Close(code, reason)).await;
    }

    async fn fail(&self, run_id: Option<AgentRunId>, code: ErrorCode, message: String) {
        let error = ServerMessage::Error {
            run_id,
            code,
            message,
        };

        let _ = self.control.send(Control::Send(error)).await;
    }

    async fn refuse(&self, run_id: AgentRunId, code: ErrorCode) {
        let _ = self
            .control
            .send(Control::Send(ServerMessage::error(Some(run_id), code)))
            .await;
    }

    async fn own_run(&self, run_id: AgentRunId) -> Option<AgentRun> {
        match self.sockets.runs.find(run_id).await {
            Ok(Some(run)) if run.user_id == self.user_id => Some(run),
            Ok(_) => {
                self.refuse(run_id, ErrorCode::NotFound).await;
                None
            }
            Err(error) => {
                tracing::error!(%error, %run_id, "could not read a run");
                self.refuse(run_id, ErrorCode::Internal).await;
                None
            }
        }
    }

    async fn run(&self, id: AgentRunId, thread_id: Uuid, input: Input) {
        if let Input::Message { text, .. }
        | Input::PlanDecision {
            decision: PlanDecision::Edit { change: text },
            ..
        } = &input
            && text.trim().is_empty()
        {
            let reason = "The text must not be empty.".to_owned();
            return self.fail(Some(id), ErrorCode::BadRequest, reason).await;
        }

        let relays = &self.sockets.relays;

        match self.sockets.runs.find(id).await {
            Ok(None) => {
                let run = AgentRun {
                    id,
                    user_id: self.user_id,
                    source: AgentRunSource::App,
                    status: AgentRunStatus::Running,
                    owner: None,
                    last_event_id: EventId::default(),
                };

                relays.start(run, Begin::Post { thread_id, input });
            }
            Ok(Some(run)) if run.user_id != self.user_id => {
                self.refuse(id, ErrorCode::NotFound).await;
            }
            Ok(Some(run)) if run.status != AgentRunStatus::Running => {
                self.refuse(id, ErrorCode::RunEnded).await;
            }
            Ok(Some(run)) => relays.start(run, Begin::After(EventId::default())),
            Err(error) => {
                tracing::error!(%error, run_id = %id, "could not read a run");
                self.refuse(id, ErrorCode::Internal).await;
            }
        }
    }

    fn act(&self, run_id: AgentRunId, action: RunAction) {
        let peer = self.clone();
        let span = info_span!("run action", %run_id);

        let acting = async move {
            let acted = timeout(peer.sockets.cancel_timeout, async {
                let run = peer.own_run(run_id).await?;
                Some(peer.sockets.relays.act(&run, &action).await)
            })
            .await;

            match acted {
                Ok(Some(Err(error))) => {
                    warn!(%error, %run_id, "the harness refused a run action");

                    let (code, message) = match error.reply() {
                        (ErrorCode::RunInProgress, message)
                            if !matches!(action, RunAction::Cancel) =>
                        {
                            (ErrorCode::NotQueued, message)
                        }
                        reply => reply,
                    };

                    peer.fail(Some(run_id), code, message).await;
                }
                Err(_) => {
                    warn!(%run_id, "a run action timed out");
                    peer.refuse(run_id, ErrorCode::HarnessError).await;
                }
                Ok(None | Some(Ok(()))) => {}
            }
        };

        tokio::spawn(self.sockets.relays.track(acting.instrument(span)));
    }

    async fn read(
        &self,
        mut stream: SplitStream<WebSocket>,
        membership: &Membership,
        expires_at: OffsetDateTime,
        done: &CancellationToken,
    ) {
        let expiry = sleep_until(deadline(expires_at));
        tokio::pin!(expiry);

        loop {
            let message = tokio::select! {
                () = done.cancelled() => return,
                () = &mut expiry => return self.close(UNAUTHORIZED, "token expired").await,
                () = self.sockets.shutdown.cancelled() => {
                    return self.close(close_code::AWAY, "the channel service is stopping").await;
                }
                message = stream.next() => message,
            };

            let data = match message {
                Some(Ok(Message::Text(text))) => Bytes::from(text),
                Some(Ok(Message::Binary(data))) => data,
                Some(Ok(Message::Ping(_) | Message::Pong(_))) => continue,
                _ => return,
            };

            match ClientMessage::parse(&data) {
                Err(reason) => self.fail(None, ErrorCode::BadRequest, reason).await,
                Ok(ClientMessage::Auth { token }) => {
                    match self.sockets.keycloak.verify(&token).await {
                        Ok(user) if user.id == self.user_id => {
                            expiry.as_mut().reset(deadline(user.expires_at));
                            membership.refresh(user);
                        }
                        refused => {
                            info!(error = ?refused.err(), "refused a socket's new token");
                            return self.close(UNAUTHORIZED, "unauthorized").await;
                        }
                    }
                }
                Ok(ClientMessage::Message {
                    id,
                    thread_id,
                    mode,
                    open_note,
                    timezone,
                    interrupt_id,
                    text,
                }) => {
                    let input = Input::Message {
                        mode,
                        open_note,
                        timezone,
                        approval: interrupt_id,
                        text,
                    };

                    self.run(id, thread_id, input).await;
                }
                Ok(ClientMessage::DecidePlan {
                    id,
                    thread_id,
                    interrupt_id,
                    decision,
                }) => {
                    let input = Input::PlanDecision {
                        interrupt_id,
                        decision,
                    };

                    self.run(id, thread_id, input).await;
                }
                Ok(ClientMessage::DecideApproval {
                    id,
                    thread_id,
                    interrupt_id,
                    decision,
                }) => {
                    let input = Input::ApprovalDecision {
                        interrupt_id,
                        decision,
                    };

                    self.run(id, thread_id, input).await;
                }
                Ok(ClientMessage::Resume {
                    run_id,
                    last_event_id,
                }) => {
                    if let Some(run) = self.own_run(run_id).await {
                        self.sockets.relays.resume(run, last_event_id);
                    }
                }
                Ok(ClientMessage::Cancel { run_id }) => self.act(run_id, RunAction::Cancel),
                Ok(ClientMessage::Edit { run_id, text }) if text.trim().is_empty() => {
                    let reason = "A message's text must not be empty.".to_owned();
                    self.fail(Some(run_id), ErrorCode::BadRequest, reason).await;
                }
                Ok(ClientMessage::Edit { run_id, text }) => self.act(run_id, RunAction::Edit(text)),
                Ok(ClientMessage::Delete { run_id }) => self.act(run_id, RunAction::Delete),
                Ok(ClientMessage::SendNow { run_id }) => self.act(run_id, RunAction::SendNow),
            }
        }
    }
}

pub(super) async fn serve(sockets: Arc<Sockets>, mut socket: WebSocket, auth: Auth) {
    let user = match auth {
        Auth::Verified(user) => user,
        Auth::Pending(permit) => {
            let handshake = timeout(
                sockets.config.auth_timeout,
                handshake(&sockets.keycloak, &mut socket),
            );

            let user = match sockets.shutdown.run_until_cancelled(handshake).await {
                Some(Ok(Some(user))) => Ok(user),
                Some(_) => Err(close(UNAUTHORIZED, "unauthorized")),
                None => Err(close(close_code::AWAY, "the channel service is stopping")),
            };

            drop(permit);

            match user {
                Ok(user) => user,
                Err(refusal) => {
                    let _ = timeout(sockets.config.write_timeout, socket.send(refusal)).await;
                    return;
                }
            }
        }
    };

    let (user_id, expires_at) = (user.id, user.expires_at);
    let (control, controls) = mpsc::channel(sockets.config.send_buffer.get());
    let (membership, events) = sockets.users.join(user);

    let started_runs = Arc::clone(&sockets.started_runs);
    let following = async move { started_runs.follow(user_id).await };
    tokio::spawn(sockets.relays.track(following));

    let peer = Peer {
        sockets,
        user_id,
        control,
    };

    let (sink, stream) = socket.split();
    let done = CancellationToken::new();

    let reader = async {
        peer.read(stream, &membership, expires_at, &done).await;
        done.cancel();
    };

    let writer = async {
        write(sink, events, controls, &peer.sockets.config, &done).await;
        done.cancel();
    };

    tokio::join!(reader, writer);
}
