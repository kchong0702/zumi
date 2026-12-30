use std::time::Duration;

use sqlx::{PgConnection, PgPool, postgres::PgListener};
use tokio::{sync::broadcast, time::sleep};
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tracing::warn;

const SIGNAL_BUFFER: usize = 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Channel {
    Pending,
    Cancels,
    Events,
    Ends,
}

impl Channel {
    const ALL: [Self; 4] = [Self::Pending, Self::Cancels, Self::Events, Self::Ends];

    fn as_str(self) -> &'static str {
        match self {
            Self::Pending => "run_pending",
            Self::Cancels => "run_cancels",
            Self::Events => "run_events",
            Self::Ends => "run_ends",
        }
    }
}

#[derive(Debug, Clone)]
pub(crate) enum Signal {
    Notified { channel: Channel, payload: String },
    Missed,
}

pub(crate) async fn notify(
    connection: &mut PgConnection,
    channel: Channel,
    payload: &str,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "SELECT FROM pg_notify(current_schema() || '.' || $1, $2)",
        channel.as_str(),
        payload
    )
    .execute(connection)
    .await?;

    Ok(())
}

async fn forward(
    mut listener: PgListener,
    channels: [(Channel, String); 4],
    sender: broadcast::Sender<Signal>,
    retry_after: Duration,
    stopping: CancellationToken,
) {
    loop {
        let received = tokio::select! {
            () = stopping.cancelled() => return,
            received = listener.try_recv() => received,
        };

        match received {
            Ok(Some(notification)) => {
                let channel = channels
                    .iter()
                    .find(|(_, name)| name == notification.channel());

                if let Some(&(channel, _)) = channel {
                    sender
                        .send(Signal::Notified {
                            channel,
                            payload: notification.payload().to_owned(),
                        })
                        .ok();
                }
            }
            Ok(None) => {
                sender.send(Signal::Missed).ok();
            }
            Err(error) => {
                warn!(%error, "the LISTEN connection failed");
                sender.send(Signal::Missed).ok();

                tokio::select! {
                    () = stopping.cancelled() => return,
                    () = sleep(retry_after) => {}
                }
            }
        }
    }
}

#[derive(Clone)]
pub struct Signals {
    sender: broadcast::Sender<Signal>,
}

impl Signals {
    pub async fn listen(
        pool: &PgPool,
        schema: &str,
        retry_after: Duration,
        tasks: &TaskTracker,
        stopping: CancellationToken,
    ) -> Result<Self, sqlx::Error> {
        let channels =
            Channel::ALL.map(|channel| (channel, format!("{schema}.{}", channel.as_str())));

        let mut listener = PgListener::connect_with(pool).await?;
        listener
            .listen_all(channels.iter().map(|(_, name)| name.as_str()))
            .await?;

        let (sender, _) = broadcast::channel(SIGNAL_BUFFER);

        tasks.spawn(forward(
            listener,
            channels,
            sender.clone(),
            retry_after,
            stopping,
        ));

        Ok(Self { sender })
    }

    pub(crate) fn subscribe(&self) -> broadcast::Receiver<Signal> {
        self.sender.subscribe()
    }
}
