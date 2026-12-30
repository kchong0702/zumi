use jiff_sqlx::{Timestamp, ToSqlx};
use sqlx::{PgConnection, types::Json};
use uuid::Uuid;

use super::domain::{Due, LastRun, RunState, Schedule, ScheduleRun, Status, When};

pub(crate) struct ScheduleRepository<'c> {
    connection: &'c mut PgConnection,
}

impl<'c> ScheduleRepository<'c> {
    pub(crate) fn new(connection: &'c mut PgConnection) -> Self {
        Self { connection }
    }

    pub(crate) async fn find(
        &mut self,
        user_id: Uuid,
        id: Uuid,
    ) -> Result<Option<Schedule>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT
                    schedules.id, user_id, task, timing AS "timing: Json<When>", timezone, enabled,
                    version, next_run_at AS "next_run_at: Timestamp", last_run.id AS "run_id?",
                    last_run.created_at AS "run_at?: Timestamp", last_run.status AS "run_state?"
                FROM schedules
                LEFT JOIN LATERAL (
                    SELECT id, created_at, status FROM schedule_runs
                    WHERE schedule_id = schedules.id ORDER BY created_at DESC LIMIT 1
                ) last_run ON true
                WHERE schedules.id = $1 AND user_id = $2
                FOR UPDATE OF schedules
            "#,
            id,
            user_id
        )
        .fetch_optional(&mut *self.connection)
        .await?
        .map(|row| {
            let last_run = match (row.run_id, row.run_at, row.run_state) {
                (Some(id), Some(at), Some(state)) => Some(LastRun {
                    id,
                    at: at.to_jiff(),
                    result: state
                        .parse::<RunState>()
                        .map_err(|error| sqlx::Error::Decode(error.into()))?,
                }),
                _ => None,
            };

            let next_run_at = row.next_run_at.map(Timestamp::to_jiff);

            Ok(Schedule {
                id: row.id,
                user_id: row.user_id,
                task: row.task,
                when: row.timing.0,
                timezone: row.timezone,
                enabled: row.enabled,
                status: Status::of(row.enabled, next_run_at, last_run.as_ref()),
                next_run_at,
                last_run,
                version: row.version,
            })
        })
        .transpose()
    }

    pub(crate) async fn find_all_by_user(
        &mut self,
        user_id: Uuid,
    ) -> Result<Vec<Schedule>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT
                    schedules.id, user_id, task, timing AS "timing: Json<When>", timezone, enabled,
                    version, next_run_at AS "next_run_at: Timestamp", last_run.id AS "run_id?",
                    last_run.created_at AS "run_at?: Timestamp", last_run.status AS "run_state?"
                FROM schedules
                LEFT JOIN LATERAL (
                    SELECT id, created_at, status FROM schedule_runs
                    WHERE schedule_id = schedules.id ORDER BY created_at DESC LIMIT 1
                ) last_run ON true
                WHERE user_id = $1
                ORDER BY next_run_at NULLS LAST, schedules.created_at DESC
            "#,
            user_id
        )
        .fetch_all(&mut *self.connection)
        .await?
        .into_iter()
        .map(|row| {
            let last_run = match (row.run_id, row.run_at, row.run_state) {
                (Some(id), Some(at), Some(state)) => Some(LastRun {
                    id,
                    at: at.to_jiff(),
                    result: state
                        .parse::<RunState>()
                        .map_err(|error| sqlx::Error::Decode(error.into()))?,
                }),
                _ => None,
            };

            let next_run_at = row.next_run_at.map(Timestamp::to_jiff);

            Ok(Schedule {
                id: row.id,
                user_id: row.user_id,
                task: row.task,
                when: row.timing.0,
                timezone: row.timezone,
                enabled: row.enabled,
                status: Status::of(row.enabled, next_run_at, last_run.as_ref()),
                next_run_at,
                last_run,
                version: row.version,
            })
        })
        .collect()
    }

    pub(crate) async fn find_due(&mut self) -> Result<Option<Schedule>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT
                    schedules.id, user_id, task, timing AS "timing: Json<When>", timezone, enabled,
                    version, next_run_at AS "next_run_at: Timestamp", last_run.id AS "run_id?",
                    last_run.created_at AS "run_at?: Timestamp", last_run.status AS "run_state?"
                FROM schedules
                LEFT JOIN LATERAL (
                    SELECT id, created_at, status FROM schedule_runs
                    WHERE schedule_id = schedules.id ORDER BY created_at DESC LIMIT 1
                ) last_run ON true
                WHERE next_run_at <= now() AND NOT EXISTS (
                    SELECT FROM schedule_runs
                    WHERE schedule_id = schedules.id AND status = 'starting'
                )
                ORDER BY next_run_at LIMIT 1 FOR UPDATE OF schedules SKIP LOCKED
            "#
        )
        .fetch_optional(&mut *self.connection)
        .await?
        .map(|row| {
            let last_run = match (row.run_id, row.run_at, row.run_state) {
                (Some(id), Some(at), Some(state)) => Some(LastRun {
                    id,
                    at: at.to_jiff(),
                    result: state
                        .parse::<RunState>()
                        .map_err(|error| sqlx::Error::Decode(error.into()))?,
                }),
                _ => None,
            };

            let next_run_at = row.next_run_at.map(Timestamp::to_jiff);

            Ok(Schedule {
                id: row.id,
                user_id: row.user_id,
                task: row.task,
                when: row.timing.0,
                timezone: row.timezone,
                enabled: row.enabled,
                status: Status::of(row.enabled, next_run_at, last_run.as_ref()),
                next_run_at,
                last_run,
                version: row.version,
            })
        })
        .transpose()
    }

    pub(crate) async fn insert(&mut self, schedule: &Schedule) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text, 0))",
            schedule.user_id
        )
        .execute(&mut *self.connection)
        .await?;

        sqlx::query!(
            "INSERT INTO schedules (id, user_id, task, timing, timezone, next_run_at) \
             VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (id) DO NOTHING",
            schedule.id,
            schedule.user_id,
            schedule.task,
            Json(&schedule.when) as _,
            schedule.timezone,
            schedule.next_run_at.map(ToSqlx::to_sqlx) as _
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(())
    }

    pub(crate) async fn update(
        &mut self,
        schedule: &Schedule,
        expected_version: i32,
    ) -> Result<bool, sqlx::Error> {
        let updated = sqlx::query!(
            "UPDATE schedules SET task = $3, timing = $4, timezone = $5, enabled = $6, \
             next_run_at = $7, version = $8 WHERE id = $1 AND version = $2",
            schedule.id,
            expected_version,
            schedule.task,
            Json(&schedule.when) as _,
            schedule.timezone,
            schedule.enabled,
            schedule.next_run_at.map(ToSqlx::to_sqlx) as _,
            schedule.version
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(updated.rows_affected() == 1)
    }

    pub(crate) async fn delete(&mut self, id: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query!("DELETE FROM schedules WHERE id = $1", id)
            .execute(&mut *self.connection)
            .await?;

        Ok(())
    }
}

pub(crate) struct ScheduleRunRepository<'c> {
    connection: &'c mut PgConnection,
}

impl<'c> ScheduleRunRepository<'c> {
    pub(crate) fn new(connection: &'c mut PgConnection) -> Self {
        Self { connection }
    }

    pub(crate) async fn find(&mut self, id: Uuid) -> Result<Option<ScheduleRun>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT id, schedule_id, status, attempts, run_after AS "run_after: Timestamp"
                FROM schedule_runs WHERE id = $1
            "#,
            id
        )
        .fetch_optional(&mut *self.connection)
        .await?
        .map(|row| {
            Ok(ScheduleRun {
                id: row.id,
                schedule_id: row.schedule_id,
                status: row
                    .status
                    .parse::<RunState>()
                    .map_err(|error| sqlx::Error::Decode(error.into()))?,
                attempts: row.attempts,
                run_after: row.run_after.map(Timestamp::to_jiff),
            })
        })
        .transpose()
    }

    pub(crate) async fn find_all_by_schedule(
        &mut self,
        schedule_id: Uuid,
        status: RunState,
    ) -> Result<Vec<ScheduleRun>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT id, schedule_id, status, attempts, run_after AS "run_after: Timestamp"
                FROM schedule_runs WHERE schedule_id = $1 AND status = $2
                FOR UPDATE
            "#,
            schedule_id,
            <&str>::from(status)
        )
        .fetch_all(&mut *self.connection)
        .await?
        .into_iter()
        .map(|row| {
            Ok(ScheduleRun {
                id: row.id,
                schedule_id: row.schedule_id,
                status: row
                    .status
                    .parse::<RunState>()
                    .map_err(|error| sqlx::Error::Decode(error.into()))?,
                attempts: row.attempts,
                run_after: row.run_after.map(Timestamp::to_jiff),
            })
        })
        .collect()
    }

    pub(crate) async fn find_all_by_expires_before(
        &mut self,
        now: jiff::Timestamp,
        max_attempts: i32,
    ) -> Result<Vec<ScheduleRun>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT id, schedule_id, status, attempts, run_after AS "run_after: Timestamp"
                FROM schedule_runs WHERE run_after <= $1 AND attempts >= $2
                FOR UPDATE
            "#,
            now.to_sqlx() as _,
            max_attempts
        )
        .fetch_all(&mut *self.connection)
        .await?
        .into_iter()
        .map(|row| {
            Ok(ScheduleRun {
                id: row.id,
                schedule_id: row.schedule_id,
                status: row
                    .status
                    .parse::<RunState>()
                    .map_err(|error| sqlx::Error::Decode(error.into()))?,
                attempts: row.attempts,
                run_after: row.run_after.map(Timestamp::to_jiff),
            })
        })
        .collect()
    }

    pub(crate) async fn find_retry(&mut self) -> Result<Option<Due>, sqlx::Error> {
        let Some(row) = sqlx::query!(
            r#"
                SELECT
                    schedule_runs.id, schedule_id, status, attempts,
                    run_after AS "run_after: Timestamp", user_id, task, timezone
                FROM schedule_runs JOIN schedules ON schedules.id = schedule_id
                WHERE run_after <= now()
                ORDER BY run_after LIMIT 1 FOR UPDATE OF schedule_runs SKIP LOCKED
            "#
        )
        .fetch_optional(&mut *self.connection)
        .await?
        else {
            return Ok(None);
        };

        Ok(Some(Due {
            run: ScheduleRun {
                id: row.id,
                schedule_id: row.schedule_id,
                status: row
                    .status
                    .parse::<RunState>()
                    .map_err(|error| sqlx::Error::Decode(error.into()))?,
                attempts: row.attempts,
                run_after: row.run_after.map(Timestamp::to_jiff),
            },
            user_id: row.user_id,
            task: row.task,
            timezone: row.timezone,
        }))
    }

    pub(crate) async fn insert(&mut self, run: &ScheduleRun) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO schedule_runs (id, schedule_id, status, attempts, run_after) \
             VALUES ($1, $2, $3, $4, $5)",
            run.id,
            run.schedule_id,
            <&str>::from(run.status),
            run.attempts,
            run.run_after.map(ToSqlx::to_sqlx) as _
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(())
    }

    pub(crate) async fn update(
        &mut self,
        run: &ScheduleRun,
        expected_status: RunState,
    ) -> Result<bool, sqlx::Error> {
        let updated = sqlx::query!(
            "UPDATE schedule_runs SET status = $3, attempts = $4, run_after = $5 \
             WHERE id = $1 AND status = $2",
            run.id,
            <&str>::from(expected_status),
            <&str>::from(run.status),
            run.attempts,
            run.run_after.map(ToSqlx::to_sqlx) as _
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(updated.rows_affected() == 1)
    }
}
