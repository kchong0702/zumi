use std::sync::Arc;

use jiff::Timestamp;
use keycloak_auth::User;
use reqwest::Method;
use serde::Deserialize;
use serde_json::json;
use sqlx::PgPool;
use tokio::time::sleep;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use tracing::{Instrument, info_span};
use uuid::Uuid;

use crate::{auth, auth::Auth, clients::harness::Harness, config};

use super::{
    domain::{
        Change, Due, HarnessRun, HarnessStatus, LastRun, NewJob, RunState, Schedule, next_run,
    },
    error::Error,
    repository::{ScheduleRepository, ScheduleRunRepository},
};

#[derive(Deserialize)]
struct GeneralThread {
    id: Uuid,
}

#[derive(Clone)]
pub(crate) struct Schedules {
    auth: Arc<Auth>,
    harness: Arc<Harness>,
    pool: PgPool,
    config: Arc<config::Schedules>,
    tasks: TaskTracker,
}

impl Schedules {
    pub(crate) fn new(
        auth: Arc<Auth>,
        harness: Arc<Harness>,
        pool: PgPool,
        config: config::Schedules,
        tasks: TaskTracker,
    ) -> Self {
        Self {
            auth,
            harness,
            pool,
            config: Arc::new(config),
            tasks,
        }
    }

    fn check_task(&self, task: &str) -> Result<(), Error> {
        let max = self.config.max_task_chars;

        if task.trim().is_empty() || task.chars().count() > max {
            return Err(Error::Task(max));
        }

        Ok(())
    }

    pub(crate) async fn create(
        &self,
        user: Uuid,
        id: Uuid,
        job: NewJob,
    ) -> Result<Schedule, Error> {
        self.check_task(&job.task)?;

        let next = next_run(&job.when, &job.timezone, Timestamp::now())?;

        let mut transaction = self.pool.begin().await?;
        let mut schedules = ScheduleRepository::new(&mut transaction);

        schedules
            .insert(&Schedule::new(id, user, job, next))
            .await?;

        let others = schedules
            .find_all_by_user(user)
            .await?
            .iter()
            .filter(|schedule| schedule.id != id)
            .count();

        if i64::try_from(others).unwrap_or(i64::MAX) >= self.config.max_per_user {
            return Err(Error::Full(self.config.max_per_user));
        }

        let schedule = schedules.find(user, id).await?.ok_or(Error::NotFound)?;

        transaction.commit().await?;

        Ok(schedule)
    }

    pub(crate) async fn list(&self, user: Uuid) -> Result<Vec<Schedule>, Error> {
        let mut connection = self.pool.acquire().await?;

        Ok(ScheduleRepository::new(&mut connection)
            .find_all_by_user(user)
            .await?)
    }

    pub(crate) async fn settle(
        &self,
        user: &User,
        schedules: &mut [Schedule],
    ) -> Result<(), Error> {
        for schedule in schedules {
            let Some(&LastRun {
                id: run,
                result: RunState::Started,
                ..
            }) = schedule.last_run.as_ref()
            else {
                continue;
            };

            let request = self.harness.request(Method::GET, &format!("runs/{run}"));

            let result = match self.harness.send::<HarnessRun>(user, request).await?.status {
                HarnessStatus::Finished => RunState::Worked,
                HarnessStatus::Error => RunState::Failed,
                HarnessStatus::Cancelled => RunState::Stopped,
                HarnessStatus::Going => continue,
            };

            let mut connection = self.pool.acquire().await?;
            let mut runs = ScheduleRunRepository::new(&mut connection);

            if let Some(mut found) = runs.find(run).await?
                && matches!(found.status, RunState::Started)
            {
                found.settle(result);
                runs.update(&found, RunState::Started).await?;
            }

            schedule.settle(result);
        }

        Ok(())
    }

    pub(crate) async fn change(
        &self,
        user: Uuid,
        id: Uuid,
        change: Change,
        version: Option<i32>,
    ) -> Result<Schedule, Error> {
        if let Some(task) = &change.task {
            self.check_task(task)?;
        }

        let mut transaction = self.pool.begin().await?;

        let mut schedule = ScheduleRepository::new(&mut transaction)
            .find(user, id)
            .await?
            .ok_or(Error::NotFound)?;

        if version.is_some_and(|version| version != schedule.version) {
            return Err(Error::Changed);
        }

        let expected_version = schedule.version;
        let stop_starting = schedule.change(change, Timestamp::now())?;

        if stop_starting {
            let mut runs = ScheduleRunRepository::new(&mut transaction);

            for mut run in runs.find_all_by_schedule(id, RunState::Starting).await? {
                run.settle(RunState::Unavailable);
                runs.update(&run, RunState::Starting).await?;
            }
        }

        let mut schedules = ScheduleRepository::new(&mut transaction);

        if !schedules.update(&schedule, expected_version).await? {
            return Err(Error::Changed);
        }

        let changed = schedules.find(user, id).await?.ok_or(Error::NotFound)?;

        transaction.commit().await?;

        Ok(changed)
    }

    pub(crate) async fn delete(&self, user: Uuid, id: Uuid) -> Result<Schedule, Error> {
        let mut transaction = self.pool.begin().await?;
        let mut schedules = ScheduleRepository::new(&mut transaction);

        let deleted = schedules.find(user, id).await?.ok_or(Error::NotFound)?;

        schedules.delete(id).await?;

        transaction.commit().await?;

        Ok(deleted)
    }

    async fn lease(&self) -> Result<Option<Due>, sqlx::Error> {
        let now = Timestamp::now();
        let retry_after = now + self.config.retry_every;
        let mut transaction = self.pool.begin().await?;

        if let Some(mut due) = ScheduleRunRepository::new(&mut transaction)
            .find_retry()
            .await?
        {
            due.run.retry(retry_after);

            ScheduleRunRepository::new(&mut transaction)
                .update(&due.run, due.run.status)
                .await?;

            transaction.commit().await?;

            return Ok(Some(due));
        }

        let Some(mut schedule) = ScheduleRepository::new(&mut transaction).find_due().await? else {
            return Ok(None);
        };

        let due = schedule.fire(Uuid::from_u128(rand::random()), now, retry_after);

        ScheduleRunRepository::new(&mut transaction)
            .insert(&due.run)
            .await?;

        if !ScheduleRepository::new(&mut transaction)
            .update(&schedule, schedule.version)
            .await?
        {
            return Ok(None);
        }

        transaction.commit().await?;

        Ok(Some(due))
    }

    async fn start_run(&self, due: &Due) -> Result<(), Error> {
        let user = self.auth.user(due.user_id).await?;

        let thread: GeneralThread = self
            .harness
            .send(
                &user,
                self.harness
                    .request(Method::POST, "threads")
                    .json(&json!({ "kind": "general" })),
            )
            .await?;

        self.harness
            .response(
                &user,
                self.harness.request(Method::POST, "runs").json(&json!({
                    "threadId": thread.id,
                    "runId": due.run.id,
                    "messages": [{ "id": due.run.id, "role": "user", "content": due.task }],
                    "state": {},
                    "tools": [],
                    "context": [],
                    "forwardedProps": { "source": "schedule", "timezone": due.timezone },
                })),
            )
            .await?;

        Ok(())
    }

    async fn start(&self, due: Due) -> Result<(), sqlx::Error> {
        let result = match self.start_run(&due).await {
            Ok(()) => RunState::Started,
            Err(Error::Auth(auth::Error::SignInNeeded | auth::Error::AccessEnded)) => {
                RunState::SignInNeeded
            }
            Err(error) => {
                tracing::warn!(%error, schedule = %due.run.schedule_id, run = %due.run.id, "a job did not start");
                return Ok(());
            }
        };

        let mut connection = self.pool.acquire().await?;
        let mut runs = ScheduleRunRepository::new(&mut connection);

        if let Some(mut run) = runs.find(due.run.id).await? {
            let expected = run.status;

            run.settle(result);
            runs.update(&run, expected).await?;
        }

        Ok(())
    }

    async fn start_due(&self) -> Result<(), sqlx::Error> {
        let mut transaction = self.pool.begin().await?;
        let mut runs = ScheduleRunRepository::new(&mut transaction);

        for mut run in runs
            .find_all_by_expires_before(Timestamp::now(), self.config.start_attempts)
            .await?
        {
            let expected = run.status;

            run.settle(RunState::Unavailable);
            runs.update(&run, expected).await?;
        }

        transaction.commit().await?;

        while let Some(due) = self.lease().await? {
            let schedules = self.clone();

            let span = info_span!(
                "scheduled run",
                schedule = %due.run.schedule_id,
                run_id = %due.run.id
            );

            let starting = async move {
                if let Err(error) = schedules.start(due).await {
                    tracing::error!(%error, "a job's start could not be recorded");
                }
            };

            self.tasks.spawn(starting.instrument(span));
        }

        Ok(())
    }

    pub(crate) async fn keep_starting_due(self, stopping: CancellationToken) {
        while stopping
            .run_until_cancelled(sleep(self.config.check_every))
            .await
            .is_some()
        {
            if let Err(error) = self.start_due().await {
                tracing::error!(%error, "due jobs could not be started");
            }
        }
    }
}
