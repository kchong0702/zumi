use std::{
    collections::HashMap,
    sync::{
        Arc, Mutex, MutexGuard, PoisonError,
        atomic::{AtomicU64, Ordering},
    },
    time::Duration,
};

use keycloak_auth::{AccessToken, Keycloak};
use serde_json::json;
use time::OffsetDateTime;
use tokio::time::{Instant, sleep, timeout};
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tracing::{Instrument, error, info_span, warn};
use uuid::Uuid;

use crate::{
    agent_runs::AgentRunRepository,
    clients::{
        harness::{self, Events, Harness},
        zumi_api::ZumiApi,
    },
    config,
    domain::{
        AgentRun, AgentRunId, AgentRunSource, AgentRunStatus, ApprovalDecision, EventId, Input,
        RunAction,
    },
    relay::{Begin, Error},
    socket::{ErrorCode, ServerMessage, StreamState},
    users::Users,
};

const TIMED_OUT: &str = "The assistant stopped responding. Send your message again.";
const MALFORMED: &str =
    "The assistant sent a reply that could not be read. Send your message again.";

struct RelayHandle {
    cancel: CancellationToken,
    generation: u64,
}

struct Relay {
    run: AgentRun,
    unsent: Option<(Uuid, Input)>,
    last: EventId,
    saved: EventId,
    saved_at: Option<Instant>,
}

enum Flow {
    Ended,
    Stopped,
    Lost,
    Dropped(Error),
}

pub struct Relays {
    running: Mutex<HashMap<AgentRunId, RelayHandle>>,
    generations: AtomicU64,
    tasks: TaskTracker,
    shutdown: CancellationToken,
    abort: CancellationToken,
    harness: Harness,
    zumi_api: Arc<ZumiApi>,
    keycloak: Arc<Keycloak>,
    runs: AgentRunRepository,
    users: Arc<Users>,
    config: config::Relay,
    audience: String,
    cancel_timeout: Duration,
    owner: Uuid,
}

impl Relays {
    #[expect(
        clippy::too_many_arguments,
        reason = "the relays share every client and setting the server builds"
    )]
    pub(crate) fn new(
        http: reqwest::Client,
        zumi_api: ZumiApi,
        keycloak: Arc<Keycloak>,
        runs: AgentRunRepository,
        users: Arc<Users>,
        harness: &config::HarnessServer,
        config: config::Relay,
        shutdown: CancellationToken,
    ) -> Self {
        Self {
            running: Mutex::default(),
            generations: AtomicU64::default(),
            tasks: TaskTracker::new(),
            shutdown,
            abort: CancellationToken::new(),
            harness: Harness::new(http, harness),
            zumi_api: Arc::new(zumi_api),
            keycloak,
            runs,
            users,
            config,
            audience: harness.audience.clone(),
            cancel_timeout: harness.cancel_timeout,
            owner: Uuid::new_v4(),
        }
    }

    fn running(&self) -> MutexGuard<'_, HashMap<AgentRunId, RelayHandle>> {
        self.running.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub(crate) fn track<F: Future<Output = ()>>(
        &self,
        task: F,
    ) -> impl Future<Output = ()> + use<F> {
        let task = self.abort.clone().run_until_cancelled_owned(task);

        self.tasks.track_future(async move {
            task.await;
        })
    }

    fn delay(&self, attempt: u32) -> Duration {
        let base = self
            .config
            .reconnect_initial
            .saturating_mul(2_u32.saturating_pow(attempt))
            .min(self.config.reconnect_max);

        base.mul_f64(fastrand::f64().mul_add(0.4, 0.8))
    }

    async fn token(&self, user_id: Uuid) -> Result<AccessToken, Error> {
        let user = self.users.freshest(user_id).ok_or(Error::NoSocket)?;

        Ok(self.keycloak.exchange(&user, &self.audience).await?)
    }

    async fn connect(&self, relay: &Relay) -> Result<Events, Error> {
        let token = self.token(relay.run.user_id).await?;

        Ok(match &relay.unsent {
            Some((thread_id, input)) => {
                let settings = self
                    .zumi_api
                    .settings(relay.run.user_id)
                    .await
                    .map_err(Error::Settings)?;

                self.harness
                    .post_run(&token, &relay.run, *thread_id, input, &settings)
                    .await?
            }
            None => self.harness.events(&token, &relay.run, relay.last).await?,
        })
    }

    async fn save(&self, relay: &mut Relay) -> bool {
        relay.saved = relay.last;
        relay.saved_at = Some(Instant::now());
        relay.run.record_progress(relay.last);

        self.runs
            .update(&relay.run, Some(self.owner))
            .await
            .unwrap_or_else(|error| {
                error!(%error, event_id = ?relay.last, "could not record a relayed event");
                true
            })
    }

    async fn finish(&self, relay: &mut Relay, status: AgentRunStatus) -> bool {
        relay.saved = relay.last;

        if let Err(error) = relay.run.finish(status, relay.last) {
            error!(%error, event_id = ?relay.last, "could not record a run's end");
            return true;
        }

        self.runs
            .update(&relay.run, Some(self.owner))
            .await
            .unwrap_or_else(|error| {
                error!(%error, event_id = ?relay.last, "could not record a run's end");
                true
            })
    }

    async fn stream(&self, relay: &mut Relay, attempt: u32, stop: &CancellationToken) -> Flow {
        let mut events = match stop.run_until_cancelled(self.connect(relay)).await {
            None => return Flow::Stopped,
            Some(Err(error)) => return Flow::Dropped(error),
            Some(Ok(events)) => events,
        };

        if let Some((_, input)) = relay.unsent.take() {
            relay.run.lease(self.owner);

            if let Err(error) = self.runs.insert(&relay.run).await {
                error!(%error, "could not record a run");
            }

            if let Input::ApprovalDecision {
                decision: ApprovalDecision::AlwaysAllow { tool },
                ..
            } = input
            {
                let zumi_api = Arc::clone(&self.zumi_api);
                let user_id = relay.run.user_id;

                let adding = async move {
                    if let Err(error) = zumi_api.always_allow(user_id, &tool).await {
                        warn!(%error, %tool, "could not always allow the tool");
                    }
                };

                tokio::spawn(self.track(adding.in_current_span()));
            }
        }

        if attempt > 0 {
            let reconnected = ServerMessage::Status {
                run_id: relay.run.id,
                state: StreamState::Reconnected,
            };

            self.users.send(relay.run.user_id, &reconnected);
        }

        loop {
            let event = match stop.run_until_cancelled(events.next()).await {
                None => return Flow::Stopped,
                Some(None) => return Flow::Dropped(Error::Ended),
                Some(Some(Err(error))) => return Flow::Dropped(error.into()),
                Some(Some(Ok(event))) => event,
            };

            if let Some(id) = event.id {
                if id <= relay.last {
                    continue;
                }

                relay.last = id;
            }

            let held = match event.end {
                Some(status) => self.finish(relay, status).await,
                None if relay
                    .saved_at
                    .is_none_or(|at| at.elapsed() >= self.config.persist_interval) =>
                {
                    self.save(relay).await
                }
                None => true,
            };

            if !held && relay.run.source != AgentRunSource::App {
                warn!("another process took over the run");
                return Flow::Lost;
            }

            let message = ServerMessage::Event {
                run_id: relay.run.id,
                event_id: event.id,
                event: event.data,
            };

            self.users.send(relay.run.user_id, &message);

            if event.end.is_some() {
                return Flow::Ended;
            }
        }
    }

    pub(crate) async fn act(&self, run: &AgentRun, action: &RunAction) -> Result<(), Error> {
        let token = self.token(run.user_id).await?;

        Ok(self.harness.act(&token, run, action).await?)
    }

    async fn fail(&self, relay: &mut Relay, code: &str, message: &str, stop: &CancellationToken) {
        if !self.finish(relay, AgentRunStatus::Error).await {
            return;
        }

        let now = OffsetDateTime::now_utc();

        let event = json!({
            "type": "RUN_ERROR",
            "code": code,
            "message": message,
            "timestamp": now.unix_timestamp() * 1000 + i64::from(now.millisecond()),
        });

        match serde_json::value::to_raw_value(&event) {
            Ok(event) => {
                let message = ServerMessage::Event {
                    run_id: relay.run.id,
                    event_id: None,
                    event,
                };

                self.users.send(relay.run.user_id, &message);
            }
            Err(error) => error!(%error, "could not encode a RUN_ERROR"),
        }

        let cancelled = timeout(
            self.cancel_timeout,
            self.act(&relay.run, &RunAction::Cancel),
        );

        match stop.run_until_cancelled(cancelled).await {
            Some(Ok(Err(error))) => warn!(%error, "could not cancel the run at the harness"),
            Some(Err(_)) => warn!("cancelling the run at the harness timed out"),
            Some(Ok(Ok(()))) | None => {}
        }
    }

    async fn follow(&self, relay: &mut Relay, stop: &CancellationToken) {
        if relay.unsent.is_none() {
            let previous_owner = relay.run.owner;

            let leased = match self.runs.insert(&relay.run).await {
                Ok(()) => {
                    relay.run.lease(self.owner);
                    self.runs.update(&relay.run, previous_owner).await
                }
                Err(error) => Err(error),
            };

            match leased {
                Ok(true) => {}
                Ok(false) if relay.run.source == AgentRunSource::App => {}
                Ok(false) => {
                    warn!("another process took over the run");
                    return;
                }
                Err(error) => {
                    error!(%error, "could not lease a run");
                    let internal = ServerMessage::error(Some(relay.run.id), ErrorCode::Internal);
                    self.users.send(relay.run.user_id, &internal);
                    return;
                }
            }
        }

        let mut attempt = 0;
        let mut dropped_at = None;
        loop {
            let relayed = relay.last;

            let error = match self.stream(relay, attempt, stop).await {
                Flow::Ended | Flow::Stopped | Flow::Lost => return,
                Flow::Dropped(error) => error,
            };

            if relay.last > relayed {
                attempt = 0;
                dropped_at = None;
            }

            if let Error::Harness(harness::Error::Malformed(reason)) = error {
                error!(reason, "the harness sent an event that can't be read");
                self.fail(relay, "malformed_event", MALFORMED, stop).await;
                return;
            }

            if error.refused() {
                warn!(%error, "the run was refused");
                let (code, message) = error.reply();

                let refusal = ServerMessage::Error {
                    run_id: Some(relay.run.id),
                    code,
                    message,
                };

                self.users.send(relay.run.user_id, &refusal);
                return;
            }

            warn!(attempt, %error, "lost the run's stream");
            let dropped_at = *dropped_at.get_or_insert_with(Instant::now);
            let delay = self.delay(attempt);

            if dropped_at.elapsed() + delay > self.config.give_up_after {
                error!(after = ?self.config.give_up_after, "gave up reconnecting to the run");
                self.fail(relay, "timeout", TIMED_OUT, stop).await;
                return;
            }

            attempt += 1;

            let reconnecting = ServerMessage::Status {
                run_id: relay.run.id,
                state: StreamState::Reconnecting {
                    attempt,
                    retry_at: OffsetDateTime::now_utc() + delay,
                },
            };

            self.users.send(relay.run.user_id, &reconnecting);

            if stop.run_until_cancelled(sleep(delay)).await.is_none() {
                return;
            }
        }
    }

    async fn relay(self: Arc<Self>, mut relay: Relay, cancel: CancellationToken, generation: u64) {
        self.follow(&mut relay, &cancel).await;

        {
            let mut running = self.running();

            if running
                .get(&relay.run.id)
                .is_some_and(|handle| handle.generation == generation)
            {
                running.remove(&relay.run.id);
            }
        }

        if relay.last > relay.saved {
            self.save(&mut relay).await;
        }
    }

    fn spawn(self: &Arc<Self>, run: AgentRun, begin: Begin, replace: bool) {
        let cancel = match run.source {
            AgentRunSource::App => match self.users.relay_token(run.user_id) {
                Some(cancel) => cancel,
                None => return,
            },
            AgentRunSource::Whatsapp => self.shutdown.child_token(),
        };

        let mut running = self.running();

        if self.shutdown.is_cancelled() {
            return;
        }

        if let Some(current) = running.get(&run.id) {
            if !replace {
                return;
            }

            current.cancel.cancel();
        }

        let generation = self.generations.fetch_add(1, Ordering::Relaxed);

        running.insert(
            run.id,
            RelayHandle {
                cancel: cancel.clone(),
                generation,
            },
        );

        let span = info_span!("relay run", run_id = %run.id);

        let (unsent, last) = match begin {
            Begin::Post { thread_id, input } => (Some((thread_id, input)), EventId::default()),
            Begin::After(last) => (None, last),
        };

        let relay = Relay {
            run,
            unsent,
            last,
            saved: last,
            saved_at: None,
        };

        tokio::spawn(
            self.track(
                Arc::clone(self)
                    .relay(relay, cancel, generation)
                    .instrument(span),
            ),
        );
    }

    pub(crate) fn start(self: &Arc<Self>, run: AgentRun, begin: Begin) {
        self.spawn(run, begin, false);
    }

    pub(crate) fn resume(self: &Arc<Self>, run: AgentRun, after: EventId) {
        self.spawn(run, Begin::After(after), true);
    }

    pub async fn shutdown(&self, shutdown_timeout: Duration) {
        self.shutdown.cancel();
        self.tasks.close();

        if timeout(shutdown_timeout, self.tasks.wait()).await.is_err() {
            warn!("cancelled the relays and sockets still open at app.shutdown_timeout");
            self.abort.cancel();
            self.tasks.wait().await;
        }
    }
}
