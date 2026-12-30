use std::{env, time::Duration};

use async_nats::jetstream::{self, Context, stream::Config as StreamConfig};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::{
    io::copy_bidirectional,
    net::{TcpListener, TcpStream},
    time::sleep,
};
use uuid::Uuid;

use crate::common::{
    Env, THREAD,
    fakes::{FakeHarness, Request, Script, harness_token},
};

struct Nats {
    url: String,
    jetstream: Context,
    stream: String,
}

impl Nats {
    async fn connect() -> Self {
        let url = env::var("NATS_URL").expect("NATS_URL names a NATS server with JetStream");

        Self {
            jetstream: jetstream::new(async_nats::connect(&url).await.unwrap()),
            stream: Uuid::new_v4().to_string(),
            url,
        }
    }

    async fn add_stream(&self, max_age: Duration) {
        self.jetstream
            .create_stream(StreamConfig {
                name: self.stream.clone(),
                subjects: vec![self.stream.clone()],
                max_age,
                ..StreamConfig::default()
            })
            .await
            .unwrap();
    }

    async fn publish(&self, message: String) {
        self.jetstream
            .publish(self.stream.clone(), message.into())
            .await
            .unwrap()
            .await
            .unwrap();
    }

    async fn announce(&self, run_id: Uuid, user: Uuid) {
        self.publish(json!({ "runId": run_id, "userId": user }).to_string())
            .await;
    }

    async fn has_readers(&self, count: usize) -> bool {
        self.jetstream
            .get_stream(&self.stream)
            .await
            .unwrap()
            .cached_info()
            .state
            .consumer_count
            == count
    }

    async fn delete_stream(&self) {
        self.jetstream.delete_stream(&self.stream).await.unwrap();
    }
}

async fn start(options: PgConnectOptions, script: Script, nats: &Nats, url: &str) -> Env {
    Env::start(options, FakeHarness::start(script).await, |config| {
        config.nats.url = Some(url.parse().unwrap());
        config.nats.runs_started_stream.clone_from(&nats.stream);
    })
    .await
}

fn followed(env: &Env, run_id: Uuid) -> Vec<Request> {
    env.harness
        .requests("GET", &format!("/runs/{run_id}/events"))
}

#[sqlx::test(migrations = false)]
async fn follows_a_run_zumi_started_on_its_own_once_for_every_socket(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let nats = Nats::connect().await;
    nats.add_stream(Duration::from_hours(1)).await;
    let env = start(options, Script::default(), &nats, &nats.url).await;
    let (user, run_id, next) = (Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());
    let mut phone = env.connect(user).await;
    let mut laptop = env.connect(user).await;

    nats.publish("not json".into()).await;
    nats.announce(run_id, user).await;

    let started = phone.expect("event").await;
    phone.expect_events(run_id, 102..=102).await;
    laptop.expect_events(run_id, 101..=102).await;

    assert_eq!(started["runId"], run_id.to_string());
    assert_eq!(
        started["event"],
        json!({ "type": "RUN_STARTED", "threadId": THREAD, "metadata": { "agent": "sothoth" } })
    );

    nats.announce(run_id, user).await;
    nats.announce(next, user).await;
    phone.expect_events(next, 101..=102).await;

    let requests = followed(&env, run_id);

    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].last_event_id.as_deref(), Some("0"));
    assert_eq!(
        requests[0].authorization,
        format!("Bearer {}", harness_token(user))
    );

    let run = env.run(run_id).await;

    assert_eq!(
        (run.user_id, run.source.as_str(), run.status.as_str()),
        (user, "app", "finished")
    );

    nats.delete_stream().await;
}

#[sqlx::test(migrations = false)]
async fn keeps_a_run_for_a_closed_app_and_never_replays_one_that_ended(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let nats = Nats::connect().await;
    let env = start(options.clone(), Script::default(), &nats, &nats.url).await;
    let (user, run_id, next) = (Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());

    nats.add_stream(Duration::from_hours(1)).await;
    nats.announce(run_id, user).await;

    env.wait_for("the reader", async || nats.has_readers(1).await)
        .await;

    sleep(Duration::from_millis(100)).await;

    assert!(followed(&env, run_id).is_empty());

    let mut app = env.connect(user).await;
    app.expect_events(run_id, 101..=102).await;
    drop(app);

    let restarted = start(options, Script::default(), &nats, &nats.url).await;

    restarted
        .wait_for("the second reader", async || nats.has_readers(2).await)
        .await;

    let mut app = restarted.connect(user).await;
    nats.announce(next, user).await;
    app.expect_events(next, 101..=102).await;

    assert!(followed(&restarted, run_id).is_empty());

    nats.delete_stream().await;
}

#[sqlx::test(migrations = false)]
async fn follows_a_run_again_when_the_app_left_before_it_ended(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let nats = Nats::connect().await;
    nats.add_stream(Duration::from_hours(1)).await;

    let script = Script {
        texts: vec!["Your research is ready"],
        post_sends: Some(2),
        events_replay: true,
        ..Script::default()
    };

    let env = start(options, script, &nats, &nats.url).await;
    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    let mut app = env.connect(user).await;
    nats.announce(run_id, user).await;
    app.expect_events(run_id, 101..=102).await;
    drop(app);

    env.wait_for("the relay to stop", async || {
        env.run(run_id).await.last_event_id == 102
    })
    .await;

    let mut app = env.connect(user).await;
    app.expect_events(run_id, 101..=102).await;

    nats.delete_stream().await;
}

#[sqlx::test(migrations = false)]
async fn forgets_a_run_older_than_the_stream_keeps(_: PgPoolOptions, options: PgConnectOptions) {
    let nats = Nats::connect().await;
    nats.add_stream(Duration::from_secs(1)).await;
    let env = start(options, Script::default(), &nats, &nats.url).await;
    let (user, old, new) = (Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());

    nats.announce(old, user).await;
    sleep(Duration::from_millis(1200)).await;
    let mut app = env.connect(user).await;
    nats.announce(new, user).await;
    app.expect_events(new, 101..=102).await;

    assert!(followed(&env, old).is_empty());

    nats.delete_stream().await;
}

#[sqlx::test(migrations = false)]
async fn serves_apps_while_nats_is_down_and_reads_once_it_answers(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let nats = Nats::connect().await;
    nats.add_stream(Duration::from_hours(1)).await;
    let reserved = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = reserved.local_addr().unwrap();
    drop(reserved);

    let env = start(options, Script::default(), &nats, &address.to_string()).await;
    let (user, run_id) = (Uuid::new_v4(), Uuid::new_v4());
    let mut app = env.connect(user).await;
    nats.announce(run_id, user).await;

    app.send(json!({ "type": "nonsense" })).await;

    assert_eq!(app.expect("error").await["runId"], Value::Null);

    let listener = TcpListener::bind(address).await.unwrap();
    let server = nats.url.replace("nats://", "");

    tokio::spawn(async move {
        while let Ok((mut client, _)) = listener.accept().await {
            let mut server = TcpStream::connect(&server).await.unwrap();

            tokio::spawn(async move { copy_bidirectional(&mut client, &mut server).await });
        }
    });

    app.expect_events(run_id, 101..=102).await;

    nats.delete_stream().await;
}
