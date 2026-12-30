use std::{
    collections::BTreeSet,
    fmt::{self, Display, Formatter},
};

use jiff::{
    Timestamp, ToSpan,
    civil::{Date, Time, Weekday},
    tz::TimeZone,
};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

/// A day of the week.
#[derive(
    Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, JsonSchema,
)]
#[serde(rename_all = "lowercase")]
pub enum Day {
    Monday,
    Tuesday,
    Wednesday,
    Thursday,
    Friday,
    Saturday,
    Sunday,
}

impl From<Weekday> for Day {
    fn from(weekday: Weekday) -> Self {
        match weekday {
            Weekday::Monday => Self::Monday,
            Weekday::Tuesday => Self::Tuesday,
            Weekday::Wednesday => Self::Wednesday,
            Weekday::Thursday => Self::Thursday,
            Weekday::Friday => Self::Friday,
            Weekday::Saturday => Self::Saturday,
            Weekday::Sunday => Self::Sunday,
        }
    }
}

/// A time of day to the minute, written as `08:00`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(try_from = "String", into = "String")]
pub struct TimeOfDay(Time);

impl TryFrom<String> for TimeOfDay {
    type Error = &'static str;

    fn try_from(time: String) -> Result<Self, Self::Error> {
        Time::strptime("%H:%M", &time)
            .map(Self)
            .map_err(|_| "the time must be HH:MM on a 24-hour clock, such as 08:00")
    }
}

impl From<TimeOfDay> for String {
    fn from(time: TimeOfDay) -> Self {
        time.to_string()
    }
}

impl Display for TimeOfDay {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> fmt::Result {
        self.0.strftime("%H:%M").fmt(formatter)
    }
}

/// When a job runs, in the job's timezone. Once a day is the most often a job can run.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(
    tag = "repeats",
    rename_all = "snake_case",
    rename_all_fields = "camelCase"
)]
pub enum When {
    /// Runs one time
    Once {
        /// The date, such as 2027-01-31
        #[schemars(with = "String")]
        date: Date,
        /// The time of day on a 24-hour clock, such as 08:00
        time: TimeOfDay,
    },
    /// Runs every week on each of the days; all seven for a daily job
    Weekly {
        /// The days of the week
        #[schemars(length(min = 1))]
        days: BTreeSet<Day>,
        /// The time of day on a 24-hour clock, such as 08:00
        time: TimeOfDay,
    },
    /// Runs every month on one day of it
    Monthly {
        /// The day of the month; a month without it uses its last day
        #[schemars(range(min = 1, max = 31))]
        day: i8,
        /// The time of day on a 24-hour clock, such as 08:00
        time: TimeOfDay,
    },
}

impl When {
    /// The first run later than `after`, none when there is none left. A time a clock change skips
    /// runs that much later, and a time it repeats runs the first time only.
    #[must_use]
    pub fn next_run(&self, timezone: &TimeZone, after: Timestamp) -> Option<Timestamp> {
        let today = after.to_zoned_datetime(timezone.clone()).date();

        let (dates, time): (Vec<Date>, _) = match self {
            Self::Once { date, time } => (vec![*date], time),
            Self::Weekly { days, time } => (
                today
                    .series(1.day())
                    .take(8)
                    .filter(|date| days.contains(&date.weekday().into()))
                    .collect(),
                time,
            ),
            Self::Monthly { day, time } => (
                today
                    .first_of_month()
                    .series(1.month())
                    .take(2)
                    .filter_map(|month| {
                        month
                            .with()
                            .day((*day).min(month.days_in_month()))
                            .build()
                            .ok()
                    })
                    .collect(),
                time,
            ),
        };

        dates
            .into_iter()
            .filter_map(|date| {
                date.to_datetime(time.0)
                    .to_zoned_datetime(timezone.clone())
                    .ok()
            })
            .map(|run| run.timestamp())
            .find(|run| *run > after)
    }
}

impl Display for When {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> fmt::Result {
        match self {
            Self::Once { date, time } => write!(formatter, "once, on {date} at {time}"),
            Self::Weekly { days, time } if days.len() == 7 => {
                write!(formatter, "every day at {time}")
            }
            Self::Weekly { days, time } => {
                let days: Vec<String> = days.iter().map(|day| format!("{day:?}")).collect();
                write!(formatter, "every {} at {time}", days.join(", "))
            }
            Self::Monthly {
                day: day @ 29..,
                time,
            } => write!(
                formatter,
                "every month on day {day} at {time}, or on the last day of a month without it"
            ),
            Self::Monthly { day, time } => {
                write!(formatter, "every month on day {day} at {time}")
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    fn next(when: Value, timezone: &str, after: &str) -> Option<String> {
        let when: When = serde_json::from_value(when).unwrap();
        let after: Timestamp = after.parse().unwrap();

        when.next_run(&TimeZone::get(timezone).unwrap(), after)
            .map(|run| run.to_string())
    }

    fn runs(when: &Value, timezone: &str, after: &str, count: usize) -> Vec<String> {
        let mut runs = vec![after.to_owned()];
        for _ in 0..count {
            let run = next(when.clone(), timezone, &runs[runs.len() - 1]).unwrap();
            runs.push(run);
        }

        runs.split_off(1)
    }

    #[test]
    fn a_one_off_runs_at_its_time_in_its_timezone_and_never_again() {
        let when = json!({ "repeats": "once", "date": "2027-01-05", "time": "08:00" });

        assert_eq!(
            next(when.clone(), "Asia/Singapore", "2027-01-01T00:00:00Z").as_deref(),
            Some("2027-01-05T00:00:00Z")
        );
        assert_eq!(
            next(when.clone(), "America/New_York", "2027-01-01T00:00:00Z").as_deref(),
            Some("2027-01-05T13:00:00Z")
        );
        assert_eq!(next(when, "Asia/Singapore", "2027-01-05T00:00:00Z"), None);
    }

    #[test]
    fn a_weekly_job_skips_the_other_days_in_its_own_timezone() {
        let weekdays = json!({
            "repeats": "weekly",
            "days": ["monday", "tuesday", "wednesday", "thursday", "friday"],
            "time": "08:00",
        });

        assert_eq!(
            runs(&weekdays, "Asia/Singapore", "2027-01-07T00:00:00Z", 2),
            ["2027-01-08T00:00:00Z", "2027-01-11T00:00:00Z"]
        );
        assert_eq!(
            next(
                json!({ "repeats": "weekly", "days": ["sunday"], "time": "07:30" }),
                "Pacific/Auckland",
                "2027-01-02T18:29:59Z",
            )
            .as_deref(),
            Some("2027-01-02T18:30:00Z")
        );
    }

    #[test]
    fn a_daily_job_keeps_its_local_time_when_the_clocks_change() {
        let every_day = |time| {
            json!({
                "repeats": "weekly",
                "days": ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
                "time": time,
            })
        };

        assert_eq!(
            runs(
                &every_day("08:00"),
                "Europe/Paris",
                "2027-03-27T12:00:00Z",
                1
            ),
            ["2027-03-28T06:00:00Z"]
        );
        assert_eq!(
            runs(
                &every_day("02:30"),
                "Europe/Paris",
                "2027-03-27T12:00:00Z",
                2
            ),
            ["2027-03-28T01:30:00Z", "2027-03-29T00:30:00Z"],
            "02:30 doesn't exist on 28 March, so it runs at 03:30"
        );
        assert_eq!(
            runs(
                &every_day("02:30"),
                "Europe/Paris",
                "2027-10-30T12:00:00Z",
                2
            ),
            ["2027-10-31T00:30:00Z", "2027-11-01T01:30:00Z"],
            "02:30 comes twice on 31 October, and only the first one runs"
        );
    }

    #[test]
    fn a_monthly_job_uses_the_last_day_of_a_month_without_its_day() {
        assert_eq!(
            runs(
                &json!({ "repeats": "monthly", "day": 31, "time": "09:00" }),
                "UTC",
                "2028-01-31T09:00:00Z",
                4,
            ),
            [
                "2028-02-29T09:00:00Z",
                "2028-03-31T09:00:00Z",
                "2028-04-30T09:00:00Z",
                "2028-05-31T09:00:00Z",
            ]
        );
    }

    #[test]
    fn a_time_must_be_hours_and_minutes() {
        for time in ["8am", "25:00", "08:00:30", ""] {
            let when = json!({ "repeats": "monthly", "day": 1, "time": time });

            assert!(serde_json::from_value::<When>(when).is_err(), "{time}");
        }
    }
}
