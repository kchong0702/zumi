mod error;
mod message;

use std::{sync::Arc, time::Duration};

use axum::{
    body::Bytes,
    extract::{
        State, WebSocketUpgrade,
        ws::{CloseFrame, Message, Utf8Bytes, WebSocket, close_code},
    },
    http::{
        HeaderMap,
        header::{AUTHORIZATION, HOST, ORIGIN},
    },
    response::Response,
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
    config,
    harness::{EventId, Input, PlanDecision, RunAction},
    relay::{Begin, Relays},
    runs::{Run, RunId, RunStatus, Runs, Source},
    started_runs::StartedRuns,
    users::{Membership, Users},
};

use error::Refused;
use message::ClientMessage;
pub(crate) use message::{ErrorCode, ServerMessage, StreamState};

const UNAUTHORIZED: u16 = 4401;

pub(crate) struct Sockets {
    pub(crate) config: config::WebSocket,
    pub(crate) cancel_timeout: Duration,
    pub(crate) keycloak: Arc<Keycloak>,
    pub(crate) users: Arc<Users>,
    pub(crate) relays: Arc<Relays>,
    pub(crate) runs: Runs,
    pub(crate) started_runs: Arc<StartedRuns>,
    pub(crate) unauthenticated: Arc<Semaphore>,
    pub(crate) shutdown: CancellationToken,
}

enum Auth {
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

fn deadline(expires_at: OffsetDateTime) -> Instant {
    Instant::now()
        + (expires_at - OffsetDateTime::now_utc())
            .try_into()
            .unwrap_or_default()
}

fn origin_allowed(headers: &HeaderMap, allowed: &[String]) -> bool {
    let Some(origin) = headers.get(ORIGIN) else {
        return true;
    };

    let Ok(origin) = origin.to_str() else {
        return false;
    };

    let host = headers.get(HOST).and_then(|host| host.to_str().ok());

    allowed
        .iter()
        .any(|allowed| allowed.eq_ignore_ascii_case(origin))
        || origin
            .split_once("://")
            .zip(host)
            .is_some_and(|((_, origin), host)| origin.eq_ignore_ascii_case(host))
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

    async fn fail(&self, run_id: Option<RunId>, code: ErrorCode, message: String) {
        let error = ServerMessage::Error {
            run_id,
            code,
            message,
        };

        let _ = self.control.send(Control::Send(error)).await;
    }

    async fn refuse(&self, run_id: RunId, code: ErrorCode) {
        let _ = self
            .control
            .send(Control::Send(ServerMessage::error(Some(run_id), code)))
            .await;
    }

    async fn own_run(&self, run_id: RunId) -> Option<Run> {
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

    async fn run(&self, id: RunId, thread_id: Uuid, input: Input) {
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
                let run = Run {
                    id,
                    user_id: self.user_id,
                    source: Source::App,
                    status: RunStatus::Running,
                };

                relays.start(run, Begin::Post { thread_id, input });
            }
            Ok(Some(run)) if run.user_id != self.user_id => {
                self.refuse(id, ErrorCode::NotFound).await;
            }
            Ok(Some(run)) if run.status != RunStatus::Running => {
                self.refuse(id, ErrorCode::RunEnded).await;
            }
            Ok(Some(run)) => relays.start(run, Begin::After(EventId::default())),
            Err(error) => {
                tracing::error!(%error, run_id = %id, "could not read a run");
                self.refuse(id, ErrorCode::Internal).await;
            }
        }
    }

    fn act(&self, run_id: RunId, action: RunAction) {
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

async fn serve(sockets: Arc<Sockets>, mut socket: WebSocket, auth: Auth) {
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

pub(crate) async fn upgrade(
    State(sockets): State<Arc<Sockets>>,
    headers: HeaderMap,
    upgrade: WebSocketUpgrade,
) -> Result<Response, Refused> {
    let auth = if let Some(header) = headers.get(AUTHORIZATION) {
        let header = header.to_str().unwrap_or_default();
        let token = header.strip_prefix("Bearer ").unwrap_or(header);

        let user = sockets.keycloak.verify(token).await.map_err(|error| {
            info!(%error, "refused a socket's token");
            Refused::Unauthorized
        })?;

        Auth::Verified(user)
    } else {
        let permit = Arc::clone(&sockets.unauthenticated)
            .try_acquire_owned()
            .map_err(|_| {
                warn!("refused a socket: too many are waiting to authenticate");
                Refused::Busy
            })?;

        Auth::Pending(permit)
    };

    if !origin_allowed(&headers, &sockets.config.allowed_origins) {
        info!(origin = ?headers.get(ORIGIN), "refused a socket's origin");
        return Err(Refused::Origin);
    }

    Ok(upgrade
        .max_message_size(sockets.config.max_message_bytes.get())
        .on_upgrade(move |socket| {
            let relays = Arc::clone(&sockets.relays);
            relays.track(serve(sockets, socket, auth))
        }))
}
