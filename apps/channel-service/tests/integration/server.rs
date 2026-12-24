use std::{future::pending, sync::Arc, time::Duration};

use axum::{Router, routing::get};
use channel_service::server::serve_until;
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    sync::Notify,
    task::JoinHandle,
    time::{sleep, timeout},
};

const WAIT: Duration = Duration::from_secs(5);

struct Server {
    client: TcpStream,
    stop: Arc<Notify>,
    serving: JoinHandle<()>,
}

impl Server {
    async fn start(router: Router, shutdown_timeout: Duration) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let stop = Arc::new(Notify::new());
        let stopped = Arc::clone(&stop);
        let serving = tokio::spawn(serve_until(
            listener,
            router,
            async move { stopped.notified().await },
            shutdown_timeout,
        ));
        let mut client = TcpStream::connect(address).await.unwrap();
        client
            .write_all(b"GET / HTTP/1.1\r\nhost: zumi\r\n\r\n")
            .await
            .unwrap();
        Self {
            client,
            stop,
            serving,
        }
    }
}

#[tokio::test]
async fn lets_an_open_request_finish() {
    let started = Arc::new(Notify::new());
    let called = Arc::clone(&started);
    let router = Router::new().route(
        "/",
        get(async move || {
            called.notify_one();
            sleep(Duration::from_millis(200)).await;
            "finished"
        }),
    );
    let mut server = Server::start(router, WAIT).await;
    started.notified().await;

    server.stop.notify_one();

    let mut response = String::new();
    server.client.read_to_string(&mut response).await.unwrap();
    assert!(response.ends_with("finished"), "got {response}");
    timeout(WAIT, server.serving).await.unwrap().unwrap();
}

#[tokio::test]
async fn cancels_a_request_still_open_at_the_timeout() {
    let open = Arc::new(());
    let still_open = Arc::downgrade(&open);
    let started = Arc::new(Notify::new());
    let called = Arc::clone(&started);
    let router = Router::new().route(
        "/",
        get(async move || {
            called.notify_one();
            pending::<()>().await;
            drop(open);
        }),
    );
    let server = Server::start(router, Duration::from_millis(100)).await;
    started.notified().await;

    server.stop.notify_one();

    timeout(WAIT, server.serving).await.unwrap().unwrap();
    assert_eq!(still_open.strong_count(), 0);
}
