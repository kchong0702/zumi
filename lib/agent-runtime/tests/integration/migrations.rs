use std::process::Stdio;

use agent_runtime::{server, storage};
use sqlx::{
    ConnectOptions, PgPool,
    migrate::Migrator,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tokio::{
    process::Command,
    time::{sleep, timeout},
};
use tonic::transport::Endpoint;
use tonic_health::pb::{
    HealthCheckRequest, health_check_response::ServingStatus, health_client::HealthClient,
};

use crate::common::{SCHEMA, WAIT, config};

static MIGRATOR: Migrator = sqlx::migrate!();

async fn tables(pool: &PgPool) -> Vec<String> {
    sqlx::query_scalar(
        "SELECT table_name::text FROM information_schema.tables \
         WHERE table_schema = $1 AND table_name <> '_sqlx_migrations' ORDER BY table_name",
    )
    .bind(SCHEMA)
    .fetch_all(pool)
    .await
    .unwrap()
}

async fn serving(socket: &str) -> bool {
    let Ok(channel) = Endpoint::try_from(format!("unix://{socket}"))
        .unwrap()
        .connect()
        .await
    else {
        return false;
    };

    HealthClient::new(channel)
        .check(HealthCheckRequest::default())
        .await
        .is_ok_and(|response| response.into_inner().status() == ServingStatus::Serving)
}

#[sqlx::test(migrations = false)]
async fn migrating_twice_then_undoing_leaves_no_tables(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let socket_dir = tempfile::tempdir().unwrap();
    let config = config(socket_dir.path().join("rt.sock"));
    let pool = storage::connect(options, &config.database);

    storage::migrate(&pool, SCHEMA).await.unwrap();
    storage::migrate(&pool, SCHEMA).await.unwrap();

    let migrated = tables(&pool).await;

    MIGRATOR.undo(&pool, 0).await.unwrap();

    assert_eq!(
        migrated,
        [
            "checkpoint_blobs",
            "checkpoint_writes",
            "checkpoints",
            "run_events",
            "runs",
            "threads"
        ]
    );
    assert_eq!(tables(&pool).await, [] as [String; 0]);
}

#[sqlx::test(migrations = false)]
async fn the_runtime_refuses_a_database_missing_a_migration(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let socket_dir = tempfile::tempdir().unwrap();
    let config = config(socket_dir.path().join("rt.sock"));
    let pool = storage::connect(options, &config.database);

    sqlx::query("CREATE SCHEMA agent_runtime")
        .execute(&pool)
        .await
        .unwrap();

    let first = MIGRATOR.iter().next().unwrap().version;
    MIGRATOR.run_to(first, &pool).await.unwrap();

    let error = server::serve(config, pool, std::future::pending())
        .await
        .unwrap_err();

    assert!(format!("{error:#}").contains("is not applied"), "{error:#}");
}

#[sqlx::test(migrations = false)]
async fn the_binary_serves_a_newer_schema_and_exits_with_its_parent(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let socket_dir = tempfile::tempdir().unwrap();
    let socket = socket_dir.path().join("rt.sock");
    let config = config(socket.clone());
    let url = options.to_url_lossy();
    let pool = storage::connect(options, &config.database);

    storage::migrate(&pool, SCHEMA).await.unwrap();

    sqlx::query(
        "INSERT INTO _sqlx_migrations (version, description, success, checksum, execution_time) \
         VALUES (99991231000000, 'from a newer runtime', true, '\\x00', 0)",
    )
    .execute(&pool)
    .await
    .unwrap();

    let mut child = Command::new(env!("CARGO_BIN_EXE_agent-runtime"))
        .current_dir(socket_dir.path())
        .env_clear()
        .env("AGENT_RUNTIME_DATABASE__URL", url.as_str())
        .env("AGENT_RUNTIME_SERVER__SOCKET", &socket)
        .env("AGENT_RUNTIME_OBSERVABILITY__LOG_LEVEL", "warn")
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();

    let socket = socket.display().to_string();
    let mut started = false;

    for _ in 0..250 {
        if serving(&socket).await {
            started = true;
            break;
        }

        sleep(std::time::Duration::from_millis(20)).await;
    }

    let interrupted = Command::new("kill")
        .args(["-INT", &child.id().unwrap().to_string()])
        .status()
        .await
        .unwrap();

    sleep(std::time::Duration::from_millis(200)).await;

    let still_serving = serving(&socket).await;

    drop(child.stdin.take());

    let exit = timeout(WAIT, child.wait()).await.unwrap().unwrap();

    assert!(started);
    assert!(interrupted.success());
    assert!(still_serving);
    assert!(exit.success());
    assert!(!socket_dir.path().join("rt.sock").exists());
}
