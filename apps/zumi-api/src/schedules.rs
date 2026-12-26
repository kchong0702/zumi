mod error;
mod firing;
mod when;

use std::{
    fmt::{self, Display, Formatter},
    sync::Arc,
};

use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::{get, patch},
};
use jiff::tz::TimeZone;
use jiff_sqlx::{Timestamp, ToSqlx};
use keycloak_auth::User;
use reqwest::Method;
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use sqlx::{PgConnection, PgPool, types};
use tokio::time::sleep;
use tokio_util::{sync::CancellationToken, task::TaskTracker};
use uuid::Uuid;

use crate::{auth::Auth, config, history::History, state::AppState};

pub(crate) use error::Error;
pub(crate) use when::When;

#[derive(Clone, Copy, Serialize, sqlx::Type)]
#[serde(rename_all = "snake_case")]
#[sqlx(type_name = "text", rename_all = "snake_case")]
enum RunState {
    Starting,
    Started,
    Worked,
    Failed,
    Stopped,
    SignInNeeded,
    Unavailable,
}

struct Row {
    id: Uuid,
    task: String,
    timing: types::Json<When>,
    timezone: String,
    enabled: bool,
    version: i32,
    next_run_at: Option<Timestamp>,
    run_id: Option<Uuid>,
    run_at: Option<Timestamp>,
    run_state: Option<RunState>,
    read_at: Timestamp,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    On,
    Paused,
    Done,
    Missed,
}

#[derive(Serialize)]
struct LastRun {
    at: Timestamp,
    result: RunState,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Schedule {
    id: Uuid,
    task: String,
    when: When,
    timezone: String,
    status: Status,
    next_run_at: Option<Timestamp>,
    last_run: Option<LastRun>,
    version: i32,
}

impl From<Row> for Schedule {
    fn from(row: Row) -> Self {
        Self {
            id: row.id,
            task: row.task,
            when: row.timing.0,
            timezone: row.timezone,
            status: match (row.enabled, row.next_run_at, row.run_state) {
                (false, ..) => Status::Paused,
                (true, Some(_), _) | (true, None, Some(RunState::Starting)) => Status::On,
                (true, None, Some(RunState::SignInNeeded | RunState::Unavailable)) => {
                    Status::Missed
                }
                (true, None, _) => Status::Done,
            },
            next_run_at: row.next_run_at,
            last_run: row
                .run_at
                .zip(row.run_state)
                .map(|(at, result)| LastRun { at, result }),
            version: row.version,
        }
    }
}

impl Display for Schedule {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> fmt::Result {
        let local = |at: Timestamp| {
            TimeZone::get(&self.timezone)
                .map(|timezone| at.to_jiff().to_zoned_datetime(timezone))
                .map_or_else(
                    |_| at.to_jiff().to_string(),
                    |at| at.strftime("%A %-d %B %Y at %H:%M").to_string(),
                )
        };

        writeln!(formatter, "id: {}", self.id)?;
        writeln!(formatter, "task: {}", self.task)?;
        writeln!(formatter, "when: {} ({})", self.when, self.timezone)?;

        match (self.status, self.next_run_at) {
            (_, Some(next)) => writeln!(formatter, "next run: {}", local(next))?,
            (Status::Paused, None) => writeln!(formatter, "next run: none, the job is paused")?,
            (Status::Missed, None) => {
                writeln!(formatter, "next run: none, the job missed its only time")?;
            }
            (Status::On, None) => writeln!(formatter, "next run: now")?,
            (Status::Done, None) => writeln!(formatter, "next run: none, the job is done")?,
        }

        if let Some(LastRun { at, result }) = &self.last_run {
            let result = match result {
                RunState::Starting => "it is starting",
                RunState::Started => "it started, and how it ended isn't known yet",
                RunState::Worked => "it worked",
                RunState::Failed => "it failed",
                RunState::Stopped => "it was stopped",
                RunState::SignInNeeded => "it didn't start, because the user must sign in again",
                RunState::Unavailable => "it didn't start, because Zumi was unavailable",
            };

            writeln!(formatter, "last run: {}, {result}", local(*at))?;
        }

        Ok(())
    }
}

#[derive(Deserialize, JsonSchema)]
pub(crate) struct NewJob {
    /// What to do each time, as a request that makes sense on its own, such as "Send me a morning
    /// brief: today's weather in Paris and the top news". Leave out when it runs.
    pub(crate) task: String,
    pub(crate) when: When,
    /// The timezone the job's time is in, as an IANA name, such as Europe/Paris
    pub(crate) timezone: String,
}

#[derive(Deserialize, JsonSchema)]
pub(crate) struct Change {
    /// What to do each time, replacing the whole text
    task: Option<String>,
    /// When it runs, replacing the whole value
    when: Option<When>,
    /// The timezone the job's time is in, as an IANA name, such as Europe/Paris
    timezone: Option<String>,
    /// False pauses the job, true resumes it
    enabled: Option<bool>,
}

#[derive(Deserialize)]
struct VersionedChange {
    version: i32,
    #[serde(flatten)]
    change: Change,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum HarnessStatus {
    Finished,
    Error,
    Cancelled,
    #[serde(other)]
    Going,
}

#[derive(Deserialize)]
struct HarnessRun {
    status: HarnessStatus,
}

fn next_run(when: &When, timezone: &str, after: Timestamp) -> Result<Timestamp, Error> {
    match when {
        When::Weekly { days, .. } if days.is_empty() => return Err(Error::NoDays),
        When::Monthly { day, .. } if !(1..=31).contains(day) => return Err(Error::DayOfMonth),
        _ => {}
    }

    let timezone = TimeZone::get(timezone).map_err(|_| Error::Timezone)?;

    when.next_run(&timezone, after.to_jiff())
        .map(ToSqlx::to_sqlx)
        .ok_or(Error::Passed)
}

async fn row(
    connection: &mut PgConnection,
    user: Uuid,
    id: Uuid,
) -> Result<Option<Row>, sqlx::Error> {
    sqlx::query_as!(
        Row,
        r#"
            SELECT
                schedules.id, task, timing AS "timing: _", timezone, enabled, version,
                next_run_at AS "next_run_at: _", last_run.id AS "run_id?",
                last_run.created_at AS "run_at?: _", last_run.status AS "run_state?: _",
                now() AS "read_at!: _"
            FROM schedules
            LEFT JOIN LATERAL (
                SELECT id, created_at, status FROM schedule_runs
                WHERE schedule_id = schedules.id ORDER BY created_at DESC LIMIT 1
            ) last_run ON true
            WHERE schedules.id = $1 AND user_id = $2
            FOR UPDATE OF schedules
        "#,
        id,
        user
    )
    .fetch_optional(connection)
    .await
}

#[derive(Clone)]
pub(crate) struct Schedules {
    auth: Auth,
    history: History,
    pool: PgPool,
    config: Arc<config::Schedules>,
    tasks: TaskTracker,
}

impl Schedules {
    pub(crate) fn new(
        auth: Auth,
        history: History,
        pool: PgPool,
        config: config::Schedules,
        tasks: TaskTracker,
    ) -> Self {
        Self {
            auth,
            history,
            pool,
            config: Arc::new(config),
            tasks,
        }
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
        let next = next_run(&job.when, &job.timezone, jiff::Timestamp::now().to_sqlx())?;
        let mut transaction = self.pool.begin().await?;

        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text, 0))",
            user
        )
        .execute(&mut *transaction)
        .await?;

        let others = sqlx::query_scalar!(
            r#"SELECT count(*) AS "count!" FROM schedules WHERE user_id = $1 AND id <> $2"#,
            user,
            id
        )
        .fetch_one(&mut *transaction)
        .await?;

        if others >= self.config.max_per_user {
            return Err(Error::Full(self.config.max_per_user));
        }

        sqlx::query!(
            "INSERT INTO schedules (id, user_id, task, timing, timezone, next_run_at) \
             VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (id) DO NOTHING",
            id,
            user,
            job.task,
            types::Json(job.when) as _,
            job.timezone,
            next as _
        )
        .execute(&mut *transaction)
        .await?;

        let row = row(&mut transaction, user, id)
            .await?
            .ok_or(Error::NotFound)?;

        transaction.commit().await?;

        Ok(row.into())
    }

    async fn rows(&self, user: Uuid) -> Result<Vec<Row>, sqlx::Error> {
        sqlx::query_as!(
            Row,
            r#"
                SELECT
                    schedules.id, task, timing AS "timing: _", timezone, enabled, version,
                    next_run_at AS "next_run_at: _", last_run.id AS "run_id?",
                    last_run.created_at AS "run_at?: _", last_run.status AS "run_state?: _",
                    now() AS "read_at!: _"
                FROM schedules
                LEFT JOIN LATERAL (
                    SELECT id, created_at, status FROM schedule_runs
                    WHERE schedule_id = schedules.id ORDER BY created_at DESC LIMIT 1
                ) last_run ON true
                WHERE user_id = $1
                ORDER BY next_run_at NULLS LAST, schedules.created_at DESC
            "#,
            user
        )
        .fetch_all(&self.pool)
        .await
    }

    pub(crate) async fn list(&self, user: Uuid) -> Result<Vec<Schedule>, Error> {
        Ok(self
            .rows(user)
            .await?
            .into_iter()
            .map(Schedule::from)
            .collect())
    }

    async fn settle_runs(&self, user: &User, rows: &mut [Row]) -> Result<(), Error> {
        for row in rows {
            let (Some(run), Some(RunState::Started)) = (row.run_id, row.run_state) else {
                continue;
            };

            let request = self.history.request(Method::GET, &format!("runs/{run}"));

            let state = match self.history.send::<HarnessRun>(user, request).await?.status {
                HarnessStatus::Finished => RunState::Worked,
                HarnessStatus::Error => RunState::Failed,
                HarnessStatus::Cancelled => RunState::Stopped,
                HarnessStatus::Going => continue,
            };

            sqlx::query!(
                "UPDATE schedule_runs SET status = $2 WHERE id = $1 AND status = 'started'",
                run,
                state as _
            )
            .execute(&self.pool)
            .await?;

            row.run_state = Some(state);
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

        let old = row(&mut transaction, user, id)
            .await?
            .ok_or(Error::NotFound)?;

        if version.is_some_and(|version| version != old.version) {
            return Err(Error::Changed);
        }

        let when = change.when.unwrap_or_else(|| old.timing.0.clone());
        let timezone = change.timezone.unwrap_or_else(|| old.timezone.clone());
        let enabled = change.enabled.unwrap_or(old.enabled);
        let moved = when != old.timing.0 || timezone != old.timezone;

        let next = if moved || (enabled && !old.enabled) {
            Some(next_run(&when, &timezone, old.read_at)?)
        } else {
            old.next_run_at
        };

        if moved || !enabled {
            sqlx::query!(
                "UPDATE schedule_runs SET status = 'unavailable', run_after = NULL \
                 WHERE schedule_id = $1 AND status = 'starting'",
                id
            )
            .execute(&mut *transaction)
            .await?;
        }

        sqlx::query!(
            "UPDATE schedules SET task = coalesce($2, task), timing = $3, timezone = $4, \
             enabled = $5, next_run_at = CASE WHEN $5 THEN $6::timestamptz END, \
             version = version + 1 WHERE id = $1",
            id,
            change.task,
            types::Json(when) as _,
            timezone,
            enabled,
            next as _
        )
        .execute(&mut *transaction)
        .await?;

        let changed = row(&mut transaction, user, id)
            .await?
            .ok_or(Error::NotFound)?;

        transaction.commit().await?;

        Ok(changed.into())
    }

    pub(crate) async fn delete(&self, user: Uuid, id: Uuid) -> Result<Schedule, Error> {
        let mut transaction = self.pool.begin().await?;

        let deleted = row(&mut transaction, user, id)
            .await?
            .ok_or(Error::NotFound)?;

        sqlx::query!("DELETE FROM schedules WHERE id = $1", id)
            .execute(&mut *transaction)
            .await?;

        transaction.commit().await?;

        Ok(deleted.into())
    }
}

async fn schedules(
    State(schedules): State<Schedules>,
    user: User,
) -> Result<Json<Vec<Schedule>>, Error> {
    let mut rows = schedules.rows(user.id).await?;

    if let Err(error) = schedules.settle_runs(&user, &mut rows).await {
        tracing::warn!(%error, "how jobs ended could not be read");
    }

    Ok(Json(rows.into_iter().map(Schedule::from).collect()))
}

async fn change_schedule(
    State(schedules): State<Schedules>,
    user: User,
    id: Result<Path<Uuid>, PathRejection>,
    change: Result<Json<VersionedChange>, JsonRejection>,
) -> Result<Json<Schedule>, Error> {
    let Path(id) = id?;
    let Json(VersionedChange { version, change }) = change?;

    Ok(Json(
        schedules.change(user.id, id, change, Some(version)).await?,
    ))
}

async fn delete_schedule(
    State(schedules): State<Schedules>,
    user: User,
    id: Result<Path<Uuid>, PathRejection>,
) -> Result<Json<Schedule>, Error> {
    let Path(id) = id?;

    Ok(Json(schedules.delete(user.id, id).await?))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/schedules", get(self::schedules))
        .route(
            "/api/schedules/{id}",
            patch(change_schedule).delete(delete_schedule),
        )
}
