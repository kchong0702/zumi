import type { TFunction } from "i18next";
import { DAYS, type Day, type When } from "../api/schedules";

export const dayName = (day: Day, length: "long" | "short") =>
  new Date(2024, 0, 1 + DAYS.indexOf(day)).toLocaleDateString([], {
    weekday: length,
  });

export const placeOf = (timezone: string) =>
  timezone === Intl.DateTimeFormat().resolvedOptions().timeZone
    ? null
    : (timezone.split("/").at(-1) ?? timezone).replaceAll("_", " ");

export function describeWhen(t: TFunction, when: When) {
  const time = new Date(`2024-01-01T${when.time}`).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  });
  if (when.repeats === "once")
    return t("schedule.when.once", {
      time,
      date: new Date(`${when.date}T00:00`).toLocaleDateString([], {
        weekday: "short",
        day: "numeric",
        month: "short",
        year: "numeric",
      }),
    });
  if (when.repeats === "monthly")
    return t(
      when.day > 28 ? "schedule.when.monthEnd" : "schedule.when.monthly",
      { time, day: when.day },
    );
  const days = DAYS.filter((day) => when.days.includes(day));
  if (days.length === 7) return t("schedule.when.daily", { time });
  if (days.join() === DAYS.slice(0, 5).join())
    return t("schedule.when.weekdays", { time });
  return t("schedule.when.weekly", {
    time,
    days: new Intl.ListFormat([]).format(
      days.map((day) => dayName(day, "long")),
    ),
  });
}
