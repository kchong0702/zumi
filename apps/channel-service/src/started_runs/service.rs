use std::{
    collections::VecDeque,
    sync::{Arc, Mutex, MutexGuard, PoisonError},
};

use async_nats::{
    ConnectOptions, ServerAddr,
    jetstream::{self, consumer::pull::OrderedConfig},
};
use futures_util::TryStreamExt;
use time::OffsetDateTime;
use tokio::time::sleep;
use tokio_util::sync::CancellationToken;
use tracing::{Instrument, error, info, info_span, warn};
use uuid::Uuid;

use crate::{
    agent_runs::AgentRunRepository,
    config::NatsServer,
    domain::{AgentRun, AgentRunId, AgentRunSource, AgentRunStatus, EventId},
    relay::{Begin, Relays},
    users::Users,
};

use super::domain::{RunStarted, StartedRun};

pub(crate) struct StartedRuns {
    kept: Mutex<VecDeque<StartedRun>>,
    runs: AgentRunRepository,
    users: Arc<Users>,
    relays: Arc<Relays>,
}

impl StartedRuns {
    pub(crate) fn new(runs: AgentRunRepository, users: Arc<Users>, relays: Arc<Relays>) -> Self {
        Self {
            kept: Mutex::default(),
            runs,
            users,
            relays,
        }
    }

    fn kept(&self) -> MutexGuard<'_, VecDeque<StartedRun>> {
        let mut kept = self.kept.lock().unwrap_or_else(PoisonError::into_inner);
        let now = OffsetDateTime::now_utc();

        while kept.front().is_some_and(|run| run.expires_at <= now) {
            kept.pop_front();
        }

        kept
    }

    fn keep(&self, run: StartedRun) {
        let mut kept = self.kept();

        if kept.iter().all(|other| other.id != run.id) {
            kept.push_back(run);
        }
    }

    pub(crate) async fn follow(&self, user_id: Uuid) {
        let ids: Vec<AgentRunId> = self
            .kept()
            .iter()
            .filter(|run| run.user_id == user_id)
            .map(|run| run.id)
            .collect();

        for id in ids {
            match self.runs.find(id).await {
                Ok(Some(run)) if run.status != AgentRunStatus::Running => {
                    self.kept().retain(|run| run.id != id);
                }
                Ok(found) => {
                    let run = AgentRun {
                        id,
                        user_id,
                        source: AgentRunSource::App,
                        status: AgentRunStatus::Running,
                        owner: found.and_then(|run| run.owner),
                        last_event_id: EventId::default(),
                    };

                    self.relays.start(run, Begin::After(EventId::default()));
                }
                Err(error) => error!(%error, run_id = %id, "could not read a started run"),
            }
        }
    }

    async fn read(&self, url: &ServerAddr, nats: &NatsServer) -> Result<(), async_nats::Error> {
        let mut options = ConnectOptions::new().name(env!("CARGO_PKG_NAME"));

        if let Some(path) = &nats.credentials {
            options = options.credentials_file(path).await?;
        }

        let stream = jetstream::new(options.connect(url).await?)
            .get_stream(&nats.runs_started_stream)
            .await?;

        let max_age = stream.cached_info().config.max_age;

        let mut messages = stream
            .create_consumer(OrderedConfig::default())
            .await?
            .messages()
            .await?;

        info!("reading the runs the harness starts");

        while let Some(message) = messages.try_next().await? {
            let RunStarted { run_id, user_id } = match serde_json::from_slice(&message.payload) {
                Ok(started) => started,
                Err(error) => {
                    error!(%error, "skipped a runs.started message that can't be read");
                    continue;
                }
            };

            self.keep(StartedRun {
                id: run_id,
                user_id,
                expires_at: message.info()?.published + max_age,
            });

            if self.users.freshest(user_id).is_none() {
                continue;
            }

            self.follow(user_id)
                .instrument(info_span!("run started", %run_id))
                .await;
        }

        Ok(())
    }

    pub(crate) async fn keep_reading(self: Arc<Self>, nats: NatsServer, stop: CancellationToken) {
        let Some(url) = &nats.url else { return };

        let reading = async {
            loop {
                if let Err(error) = Box::pin(self.read(url, &nats)).await {
                    warn!(%error, "could not read the runs the harness starts");
                }

                sleep(nats.retry_every).await;
            }
        };

        stop.run_until_cancelled(reading).await;
    }
}
