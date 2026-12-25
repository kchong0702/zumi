mod error;

use std::time::Duration;

use async_nats::{
    ConnectOptions, ServerAddr,
    header::NATS_MESSAGE_ID,
    jetstream::{self, AckKind, Message, consumer::pull},
};
use futures_util::TryStreamExt;
use serde::Deserialize;
use serde_json::json;
use tokio::time::sleep;
use tokio_util::sync::CancellationToken;
use tracing::{Instrument, error, info, info_span, warn};
use uuid::Uuid;

use crate::{
    auth::{self, Auth},
    config::NatsServer,
    history::{self, History, NewThread, ThreadKind},
};

use error::Error;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Refresh {
    user_id: Uuid,
    source_id: Uuid,
}

pub(crate) struct Refreshes {
    auth: Auth,
    history: History,
}

impl Refreshes {
    pub(crate) fn new(auth: Auth, history: History) -> Self {
        Self { auth, history }
    }

    async fn start_run(&self, refresh: &Refresh, run_id: Uuid) -> Result<(), Error> {
        let user = self.auth.user(refresh.user_id).await?;

        let thread = NewThread {
            kind: ThreadKind::Background,
            subject: Some("source_refresh".to_owned()),
        };

        self.history
            .start_run(
                &user,
                &thread,
                run_id,
                "A source my notes cite has changed. Update the notes that cite it.",
                json!({ "source": "schedule", "refresh": refresh.source_id }),
            )
            .await?;

        Ok(())
    }

    async fn start(&self, message: &Message, retry_every: Duration) -> AckKind {
        let message_id = message
            .headers
            .as_ref()
            .and_then(|headers| headers.get(NATS_MESSAGE_ID));

        let (Some(message_id), Ok(refresh)) = (
            message_id,
            serde_json::from_slice::<Refresh>(&message.payload),
        ) else {
            error!("dropped a refreshes message that can't be read");
            return AckKind::Term;
        };

        let Refresh { user_id, source_id } = refresh;
        let run_id = Uuid::new_v5(&source_id, format!("{user_id} {message_id}").as_bytes());
        let starting = async {
            match self.start_run(&refresh, run_id).await {
                Ok(()) => AckKind::Ack,
                Err(
                    error @ (Error::Auth(auth::Error::SignInNeeded | auth::Error::AccessEnded)
                    | Error::History(history::Error::Invalid)),
                ) => {
                    warn!(%error, "dropped a source refresh");
                    AckKind::Term
                }
                Err(error) => {
                    warn!(%error, "a source refresh did not start");
                    AckKind::Nak(Some(retry_every))
                }
            }
        };

        starting
            .instrument(info_span!("source refresh", %run_id, %user_id, %source_id))
            .await
    }

    async fn read(&self, url: &ServerAddr, nats: &NatsServer) -> Result<(), async_nats::Error> {
        let mut options = ConnectOptions::new().name(env!("CARGO_PKG_NAME"));

        if let Some(path) = &nats.credentials {
            options = options.credentials_file(path).await?;
        }

        let consumer = jetstream::new(options.connect(url).await?)
            .get_stream(&nats.refreshes_stream)
            .await?
            .create_consumer(pull::Config {
                durable_name: Some(nats.refreshes_consumer.clone()),
                ack_wait: nats.ack_wait,
                ..pull::Config::default()
            })
            .await?;

        let mut messages = consumer
            .stream()
            .max_messages_per_batch(1)
            .messages()
            .await?;

        info!("reading the source refreshes");

        while let Some(message) = messages.try_next().await? {
            let answer = self.start(&message, nats.retry_every).await;
            message.ack_with(answer).await?;
        }

        Ok(())
    }

    pub(crate) async fn keep_starting(self, nats: NatsServer, stopping: CancellationToken) {
        let Some(url) = &nats.url else { return };

        let reading = async {
            loop {
                if let Err(error) = Box::pin(self.read(url, &nats)).await {
                    warn!(%error, "could not read the source refreshes");
                }

                sleep(nats.retry_every).await;
            }
        };

        stopping.run_until_cancelled(reading).await;
    }
}

#[cfg(test)]
mod tests {
    use serde_json::{Map, Value};
    use uuid::Uuid;

    use super::Refresh;

    #[test]
    fn reads_what_the_schema_requires() {
        let schema: Value =
            serde_json::from_str(include_str!("../../../lib/nats/refreshes.schema.json")).unwrap();

        let message: Map<String, Value> = schema["required"]
            .as_array()
            .unwrap()
            .iter()
            .zip(1_u128..)
            .map(|(name, id)| {
                let id = Uuid::from_u128(id).to_string();
                (name.as_str().unwrap().to_owned(), id.into())
            })
            .collect();

        let refresh: Refresh = serde_json::from_value(message.clone().into()).unwrap();

        assert_eq!(message["userId"], refresh.user_id.to_string());
        assert_eq!(message["sourceId"], refresh.source_id.to_string());
    }
}
