mod when;

use std::fmt::{self, Display, Formatter};

use jiff::{Timestamp, tz::TimeZone};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use strum::{EnumString, IntoStaticStr};
use uuid::Uuid;

use super::error::Error;

pub(crate) use when::When;

#[derive(Clone, Copy, Serialize, EnumString, IntoStaticStr)]
#[serde(rename_all = "snake_case")]
#[strum(serialize_all = "snake_case")]
pub(crate) enum RunState {
    Starting,
    Started,
    Worked,
    Failed,
    Stopped,
    SignInNeeded,
    Unavailable,
}

#[derive(Serialize)]
pub(crate) struct LastRun {
    #[serde(skip)]
    pub(crate) id: Uuid,
    pub(crate) at: Timestamp,
    pub(crate) result: RunState,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Status {
    On,
    Paused,
    Done,
    Missed,
}

impl Status {
    pub(crate) fn of(
        enabled: bool,
        next_run_at: Option<Timestamp>,
        last_run: Option<&LastRun>,
    ) -> Self {
        match (enabled, next_run_at, last_run.map(|run| run.result)) {
            (false, ..) => Self::Paused,
            (true, Some(_), _) | (true, None, Some(RunState::Starting)) => Self::On,
            (true, None, Some(RunState::SignInNeeded | RunState::Unavailable)) => Self::Missed,
            (true, None, _) => Self::Done,
        }
    }
}

pub(crate) struct ScheduleRun {
    pub(crate) id: Uuid,
    pub(crate) schedule_id: Uuid,
    pub(crate) status: RunState,
    pub(crate) attempts: i32,
    pub(crate) run_after: Option<Timestamp>,
}

impl ScheduleRun {
    pub(crate) fn retry(&mut self, after: Timestamp) {
        self.attempts += 1;
        self.run_after = Some(after);
    }

    pub(crate) fn settle(&mut self, result: RunState) {
        self.status = result;
        self.run_after = None;
    }
}

pub(crate) struct Due {
    pub(crate) run: ScheduleRun,
    pub(crate) user_id: Uuid,
    pub(crate) task: String,
    pub(crate) timezone: String,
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
    pub(crate) task: Option<String>,
    /// When it runs, replacing the whole value
    when: Option<When>,
    /// The timezone the job's time is in, as an IANA name, such as Europe/Paris
    timezone: Option<String>,
    /// False pauses the job, true resumes it
    enabled: Option<bool>,
}

#[derive(Deserialize)]
pub(crate) struct VersionedChange {
    pub(crate) version: i32,
    #[serde(flatten)]
    pub(crate) change: Change,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum HarnessStatus {
    Finished,
    Error,
    Cancelled,
    #[serde(other)]
    Going,
}

#[derive(Deserialize)]
pub(crate) struct HarnessRun {
    pub(crate) status: HarnessStatus,
}

pub(crate) fn next_run(when: &When, timezone: &str, after: Timestamp) -> Result<Timestamp, Error> {
    match when {
        When::Weekly { days, .. } if days.is_empty() => return Err(Error::NoDays),
        When::Monthly { day, .. } if !(1..=31).contains(day) => return Err(Error::DayOfMonth),
        _ => {}
    }

    let timezone = TimeZone::get(timezone).map_err(|_| Error::Timezone)?;

    when.next_run(&timezone, after).ok_or(Error::Passed)
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Schedule {
    pub(crate) id: Uuid,
    #[serde(skip)]
    pub(crate) user_id: Uuid,
    pub(crate) task: String,
    pub(crate) when: When,
    pub(crate) timezone: String,
    #[serde(skip)]
    pub(crate) enabled: bool,
    pub(crate) status: Status,
    pub(crate) next_run_at: Option<Timestamp>,
    pub(crate) last_run: Option<LastRun>,
    pub(crate) version: i32,
}

impl Schedule {
    pub(crate) fn new(id: Uuid, user_id: Uuid, job: NewJob, next_run_at: Timestamp) -> Self {
        Self {
            id,
            user_id,
            task: job.task,
            when: job.when,
            timezone: job.timezone,
            enabled: true,
            status: Status::On,
            next_run_at: Some(next_run_at),
            last_run: None,
            version: 1,
        }
    }

    pub(crate) fn change(&mut self, change: Change, now: Timestamp) -> Result<bool, Error> {
        let when = change.when.unwrap_or_else(|| self.when.clone());
        let timezone = change.timezone.unwrap_or_else(|| self.timezone.clone());
        let enabled = change.enabled.unwrap_or(self.enabled);
        let moved = when != self.when || timezone != self.timezone;

        let next = if moved || (enabled && !self.enabled) {
            Some(next_run(&when, &timezone, now)?)
        } else {
            self.next_run_at
        };

        if let Some(task) = change.task {
            self.task = task;
        }

        self.when = when;
        self.timezone = timezone;
        self.enabled = enabled;
        self.next_run_at = next.filter(|_| enabled);
        self.version += 1;
        self.status = Status::of(self.enabled, self.next_run_at, self.last_run.as_ref());

        Ok(moved || !enabled)
    }

    pub(crate) fn fire(&mut self, run_id: Uuid, now: Timestamp, retry_after: Timestamp) -> Due {
        let after = self.next_run_at.map_or(now, |due| due.max(now));

        self.next_run_at = next_run(&self.when, &self.timezone, after).ok();

        Due {
            run: ScheduleRun {
                id: run_id,
                schedule_id: self.id,
                status: RunState::Starting,
                attempts: 1,
                run_after: Some(retry_after),
            },
            user_id: self.user_id,
            task: self.task.clone(),
            timezone: self.timezone.clone(),
        }
    }

    pub(crate) fn settle(&mut self, result: RunState) {
        if let Some(last_run) = &mut self.last_run {
            last_run.result = result;
        }

        self.status = Status::of(self.enabled, self.next_run_at, self.last_run.as_ref());
    }
}

impl Display for Schedule {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> fmt::Result {
        let local = |at: Timestamp| {
            TimeZone::get(&self.timezone)
                .map(|timezone| at.to_zoned_datetime(timezone))
                .map_or_else(
                    |_| at.to_string(),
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

        if let Some(LastRun { at, result, .. }) = &self.last_run {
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
