pub mod fakes;

use std::{
    num::{NonZeroU16, NonZeroUsize},
    ops::RangeInclusive,
    sync::Arc,
    time::Duration,
};

use channel_service::{
    agent_runs::AgentRunRepository,
    config::{
        App, Config, Database, Environment, HarnessServer, NatsServer, Relay, WebSocket,
        ZumiApiServer,
    },
    db,
    relay::Relays,
    server,
};
use fakes::{CLIENT_SECRET, FakeHarness, FakeKeycloak, FakeZumiApi};
use futures_util::{SinkExt, StreamExt};
use secrecy::SecretString;
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tokio::{net::TcpStream, time::timeout};
use tokio_tungstenite::{
    MaybeTlsStream, WebSocketStream, connect_async,
    tungstenite::{
        self, Message,
        client::IntoClientRequest,
        http::{HeaderName, HeaderValue},
    },
};
use uuid::Uuid;

pub const WAIT: Duration = Duration::from_secs(5);
pub const THREAD: Uuid = Uuid::from_u128(10);

pub fn user_message(id: Uuid, text: &str) -> Value {
    json!({
        "type": "message",
        "id": id,
        "threadId": THREAD,
        "content": [{ "type": "text", "text": text }],
    })
}

pub fn config(keycloak: &FakeKeycloak, harness: &FakeHarness, zumi_api: &FakeZumiApi) -> Config {
    Config {
        app: App {
            env: Environment::Dev,
            host: "127.0.0.1".parse().unwrap(),
            port: NonZeroU16::MIN,
            header_timeout: WAIT,
            request_timeout: WAIT,
            shutdown_timeout: WAIT,
        },
        observability: telemetry::Config {
            service_name: "channel-service".into(),
            log_level: "info".into(),
            log_format: telemetry::LogFormat::Text,
            tracing_enabled: false,
            trace_level: "info".into(),
            metrics_enabled: false,
            otlp_endpoint: "http://127.0.0.1:9".parse().unwrap(),
        },
        database: Database {
            url: SecretString::default(),
            schema_name: "channel".into(),
        },
        auth: keycloak_auth::Config {
            url: keycloak.url.parse().unwrap(),
            public_url: keycloak.url.parse().unwrap(),
            realm: "zumi".into(),
            client_id: "zumi-channel".into(),
            client_secret: CLIENT_SECRET.into(),
        },
        harness: HarnessServer {
            url: harness.url.parse().unwrap(),
            audience: "zumi-harness".into(),
            idle_timeout: WAIT,
            max_event_bytes: NonZeroUsize::new(1 << 20).unwrap(),
            cancel_timeout: WAIT,
        },
        zumi_api: ZumiApiServer {
            url: zumi_api.url.parse().unwrap(),
            timeout: WAIT,
        },
        nats: NatsServer {
            url: None,
            credentials: None,
            runs_started_stream: "runs_started".into(),
            retry_every: Duration::from_millis(50),
        },
        relay: Relay {
            reconnect_initial: Duration::from_millis(10),
            reconnect_max: Duration::from_millis(40),
            give_up_after: WAIT,
            persist_interval: Duration::from_secs(3600),
        },
        websocket: WebSocket {
            allowed_origins: vec!["tauri://localhost".into()],
            auth_timeout: Duration::from_millis(200),
            send_buffer: NonZeroUsize::new(64).unwrap(),
            write_timeout: WAIT,
            ping_interval: Duration::from_secs(3600),
            max_unauthenticated: NonZeroUsize::new(64).unwrap(),
            max_message_bytes: NonZeroUsize::new(32 << 10).unwrap(),
        },
    }
}

#[derive(Debug, sqlx::FromRow)]
pub struct StoredRun {
    pub user_id: Uuid,
    pub source: String,
    pub status: String,
    pub last_event_id: i64,
    pub owner: Option<Uuid>,
}

#[derive(Debug)]
pub enum Frame {
    Message(Value),
    Closed(Option<u16>),
}

pub struct Client {
    socket: WebSocketStream<MaybeTlsStream<TcpStream>>,
}

impl Client {
    pub async fn send_text(&mut self, text: &str) {
        self.socket.send(Message::text(text)).await.unwrap();
    }

    pub async fn send(&mut self, message: Value) {
        self.send_text(&message.to_string()).await;
    }

    pub async fn next_within(&mut self, wait: Duration) -> Option<Frame> {
        timeout(wait, async {
            loop {
                match self.socket.next().await {
                    Some(Ok(Message::Text(text))) => {
                        return Frame::Message(serde_json::from_str(&text).unwrap());
                    }
                    Some(Ok(Message::Close(frame))) => {
                        return Frame::Closed(frame.map(|frame| frame.code.into()));
                    }
                    Some(Ok(_)) => {}
                    Some(Err(_)) | None => return Frame::Closed(None),
                }
            }
        })
        .await
        .ok()
    }

    pub async fn next(&mut self) -> Frame {
        self.next_within(WAIT).await.expect("a message within 5 s")
    }

    pub async fn expect_message(&mut self) -> Value {
        match self.next().await {
            Frame::Message(message) => message,
            frame @ Frame::Closed(_) => panic!("got {frame:?}, want a message"),
        }
    }

    pub async fn expect(&mut self, kind: &str) -> Value {
        match self.next().await {
            Frame::Message(message) if message["type"] == kind => message,
            frame => panic!("got {frame:?}, want a {kind} message"),
        }
    }

    pub async fn expect_events(&mut self, run_id: Uuid, ids: RangeInclusive<i64>) {
        for id in ids {
            let message = self.expect("event").await;

            assert_eq!(
                (&message["runId"], &message["eventId"]),
                (&Value::from(run_id.to_string()), &Value::from(id)),
                "got {message}, want event {id} of run {run_id}",
            );
        }
    }

    pub async fn expect_closed(&mut self, code: u16) {
        loop {
            match self.next().await {
                Frame::Message(_) => {}
                Frame::Closed(got) => {
                    assert_eq!(got, Some(code), "socket closed with {got:?}, want {code}");

                    return;
                }
            }
        }
    }
}

pub struct Env {
    pub keycloak: Arc<FakeKeycloak>,
    pub harness: Arc<FakeHarness>,
    pub zumi_api: Arc<FakeZumiApi>,
    pub db: PgPool,
    pub relays: Arc<Relays>,
    pub address: String,
}

impl Env {
    pub async fn start(
        options: PgConnectOptions,
        harness: Arc<FakeHarness>,
        adjust: impl FnOnce(&mut Config),
    ) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let zumi_api = FakeZumiApi::start().await;
        let mut config = config(&keycloak, &harness, &zumi_api);
        adjust(&mut config);
        let pool = db::connect(options.clone(), "channel");
        db::migrate(&pool, "channel").await.unwrap();
        let runs = AgentRunRepository::new(pool);
        let (router, relays) = server::build(config, runs).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        let db = PgPoolOptions::new()
            .connect_with(options.options([("search_path", "channel")]))
            .await
            .unwrap();

        Self {
            keycloak,
            harness,
            zumi_api,
            db,
            relays,
            address,
        }
    }

    pub async fn dial(&self, headers: &[(&str, &str)]) -> Result<Client, tungstenite::Error> {
        let mut request = format!("ws://{}/ws", self.address)
            .into_client_request()
            .unwrap();

        for (name, value) in headers {
            request.headers_mut().insert(
                HeaderName::from_bytes(name.as_bytes()).unwrap(),
                HeaderValue::from_str(value).unwrap(),
            );
        }

        let (socket, _) = timeout(WAIT, connect_async(request)).await.unwrap()?;

        Ok(Client { socket })
    }

    pub async fn connect(&self, user: Uuid) -> Client {
        let bearer = format!("Bearer {}", self.keycloak.token(user, |_| {}));
        let mut client = self.dial(&[("authorization", &bearer)]).await.unwrap();
        client.expect("ready").await;

        client
    }

    pub async fn run(&self, id: Uuid) -> StoredRun {
        sqlx::query_as(
            "SELECT user_id, source, status, last_event_id, owner FROM agent_runs WHERE id = $1",
        )
        .bind(id)
        .fetch_one(&self.db)
        .await
        .unwrap()
    }

    pub async fn wait_for(&self, what: &str, done: impl AsyncFn() -> bool) {
        timeout(WAIT, async {
            while !done().await {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .unwrap_or_else(|_| panic!("timed out waiting for {what}"));
    }
}
