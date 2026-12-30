mod cancels;
mod claim;
mod close;
mod error;
mod heartbeat;
mod lease;
mod registry;
mod steers;
mod sweep;
mod writes;

use sqlx::PgPool;
use tokio::{
    sync::{mpsc, watch},
    time::Instant,
};
use tokio_stream::wrappers::ReceiverStream;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tonic::{Request, Response, Status, Streaming};

use crate::{
    config::{Leases, Streams},
    proto::{LeaseRequest, LeaseResponse, worker_service_server},
    signals::Signals,
};

use registry::Registry;

const LEASE_FRAMES_BUFFER: usize = 16;

#[derive(Clone)]
pub struct WorkerService {
    pool: PgPool,
    signals: Signals,
    registry: Registry,
    leases: Leases,
    streams: Streams,
    tasks: TaskTracker,
    stopping: CancellationToken,
}

impl WorkerService {
    #[must_use]
    pub fn start(
        pool: PgPool,
        signals: Signals,
        leases: Leases,
        streams: Streams,
        tasks: TaskTracker,
        stopping: CancellationToken,
    ) -> Self {
        let worker = Self {
            pool,
            signals,
            registry: Registry::default(),
            leases,
            streams,
            tasks,
            stopping,
        };
        let (renewed, renewals) = watch::channel(Instant::now());

        worker
            .tasks
            .spawn(heartbeat::renew_leases(worker.clone(), renewed));
        worker
            .tasks
            .spawn(heartbeat::fail_stop(worker.clone(), renewals));
        worker
            .tasks
            .spawn(cancels::listen_for_cancels(worker.clone()));
        worker.tasks.spawn(sweep::sweep(worker.clone()));

        worker
    }
}

#[tonic::async_trait]
impl worker_service_server::WorkerService for WorkerService {
    type LeaseStream = ReceiverStream<Result<LeaseResponse, Status>>;

    async fn lease(
        &self,
        request: Request<Streaming<LeaseRequest>>,
    ) -> Result<Response<Self::LeaseStream>, Status> {
        let (outbound, frames) = mpsc::channel(LEASE_FRAMES_BUFFER);

        self.tasks
            .spawn(lease::lease(self.clone(), request.into_inner(), outbound));

        Ok(Response::new(ReceiverStream::new(frames)))
    }
}
