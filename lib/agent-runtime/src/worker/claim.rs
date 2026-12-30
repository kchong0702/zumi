use sqlx::{PgConnection, PgPool};
use tokio::sync::mpsc::UnboundedReceiver;
use tokio_util::sync::CancellationToken;

use crate::{
    domain::{Lease, RunId, ThreadId},
    proto::lease_response::Leased,
    runs::find,
    signals::{self, Channel},
};

use super::{
    registry::{Control, Registry},
    steers::steered,
};

pub(crate) struct Claim {
    pub lease: Lease,
    pub thread_id: ThreadId,
    pub leased: Leased,
    pub control: UnboundedReceiver<Control>,
}

async fn resuming(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: RunId,
) -> Result<bool, sqlx::Error> {
    let writer = sqlx::query_scalar!(
        r#"
            SELECT run_id AS "run_id: RunId"
            FROM checkpoints
            WHERE thread_id = $1 AND checkpoint_ns = ''
            ORDER BY seq DESC
            LIMIT 1
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await?;

    Ok(writer.flatten() == Some(run_id))
}

pub(crate) async fn claim(
    pool: &PgPool,
    registry: &Registry,
    graph_ids: &[String],
    stopping: &CancellationToken,
) -> Result<Option<Claim>, sqlx::Error> {
    let mut transaction = pool.begin().await?;

    let Some(claimed) = sqlx::query!(
        r#"
            UPDATE runs
            SET status = 'running', attempt = attempt + 1, heartbeat_at = now(),
                started_at = coalesce(started_at, now())
            WHERE id = (
                SELECT id FROM runs
                WHERE status = 'pending' AND graph_id = ANY($1)
                ORDER BY created_at, id
                LIMIT 1
                FOR NO KEY UPDATE SKIP LOCKED
            )
            RETURNING id AS "id: RunId", thread_id AS "thread_id: ThreadId", attempt, input
        "#,
        graph_ids
    )
    .fetch_optional(&mut *transaction)
    .await?
    else {
        return Ok(None);
    };

    if stopping.is_cancelled() {
        return Ok(None);
    }

    let lease = Lease {
        run_id: claimed.id,
        attempt: claimed.attempt,
    };

    let run = find(&mut transaction, lease.run_id)
        .await?
        .ok_or(sqlx::Error::RowNotFound)?;
    let resuming = resuming(&mut transaction, claimed.thread_id, lease.run_id).await?;
    let steered = if lease.attempt > 1 {
        steered(&mut transaction, lease.run_id).await?
    } else {
        Vec::new()
    };

    signals::notify(&mut transaction, Channel::Events, &lease.run_id.to_string()).await?;

    let control = registry.hold(lease);

    if let Err(error) = transaction.commit().await {
        registry.release(lease);
        return Err(error);
    }

    registry.confirm(lease);

    Ok(Some(Claim {
        lease,
        thread_id: claimed.thread_id,
        leased: Leased {
            run: Some(run.into()),
            input: claimed.input,
            resuming,
            steered,
        },
        control,
    }))
}
