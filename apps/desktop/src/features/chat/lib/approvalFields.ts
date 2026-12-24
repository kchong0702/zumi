import { RRule } from "rrule";
import type { When } from "@/features/schedule";

const ORDER = [
  "from",
  "date",
  "to",
  "cc",
  "bcc",
  "subject",
  "summary",
  "startTime",
  "endTime",
  "allDay",
  "recurrenceData",
  "timeZone",
  "location",
  "calendar",
  "attendees",
  "addedAttendees",
  "removedAttendeeEmails",
  "attachments",
  "when",
  "timezone",
];

const LONG = new Set(["body", "description", "forwardText", "task"]);

const MARKDOWN = new Set(["body", "forwardText"]);

const IDS = new Set(["id", "calendarId", "draftId", "eventId", "messageId"]);

const NOTES = new Set(["link", "oneOfSeries", "shortened"]);

const EDITABLE = new Set([
  "to",
  "cc",
  "bcc",
  "subject",
  "body",
  "summary",
  "location",
  "description",
  "forwardText",
]);

const TIME = /^(.+T.+?)(Z|[+-]\d{2}:?\d{2})?$/;

const place = (name: string) => {
  const index = ORDER.indexOf(name);
  return index === -1 ? ORDER.length : index;
};

const isEmpty = (value: unknown) =>
  value === null ||
  value === undefined ||
  value === "" ||
  (Array.isArray(value) && value.length === 0);

export function isWhen(value: unknown): value is When {
  if (typeof value !== "object" || value === null) return false;
  const when = value as Record<string, unknown>;
  if (typeof when.time !== "string") return false;
  if (when.repeats === "once") return typeof when.date === "string";
  if (when.repeats === "monthly") return typeof when.day === "number";
  return when.repeats === "weekly" && Array.isArray(when.days);
}

const offsetHere = (at: Date) => {
  const minutes = -at.getTimezoneOffset();
  const pad = (part: number) => String(Math.trunc(part)).padStart(2, "0");
  const ahead = Math.abs(minutes);
  return `${minutes < 0 ? "-" : "+"}${pad(ahead / 60)}:${pad(ahead % 60)}`;
};

function timeText(
  name: string,
  text: string,
  allDay: boolean,
  showOffset: boolean,
) {
  if (name === "date") {
    const at = new Date(text);
    return Number.isNaN(at.getTime())
      ? text
      : at.toLocaleString([], { dateStyle: "full", timeStyle: "short" });
  }
  const [, local, offset] = text.match(TIME) ?? [];
  if (allDay || !local) {
    const day = new Date(`${text.slice(0, 10)}T00:00`);
    if (!/^\d{4}-/.test(text) || Number.isNaN(day.getTime())) return text;
    if (name === "endTime" && allDay) day.setDate(day.getDate() - 1);
    return day.toLocaleDateString([], { dateStyle: "full" });
  }
  const at = new Date(local);
  if (Number.isNaN(at.getTime())) return text;
  const shown = at.toLocaleString([], {
    dateStyle: "full",
    timeStyle: "short",
  });
  return offset && (showOffset || offset !== offsetHere(at))
    ? `${shown} (UTC${offset.replace("Z", "")})`
    : shown;
}

function repeatText(rule: string) {
  if (!rule.startsWith("RRULE:") || rule.includes("BYSETPOS")) return rule;
  try {
    const parsed = RRule.fromString(rule);
    return parsed.isFullyConvertibleToText() ? parsed.toText() : rule;
  } catch {
    return rule;
  }
}

export function textOf(
  name: string,
  value: unknown,
  allDay = false,
  showOffset = false,
): string {
  if (isEmpty(value)) return "";
  if (Array.isArray(value))
    return value.map((item) => textOf(name, item)).join(", ");
  if (typeof value === "object" && value !== null)
    return "email" in value && Object.keys(value).length === 1
      ? String(value.email)
      : JSON.stringify(value);
  if (name === "recurrenceData") return repeatText(String(value));
  if (typeof value === "string" && (name.endsWith("Time") || name === "date"))
    return timeText(name, value, allDay, showOffset);
  return String(value);
}

export function approvalFields(
  args: Record<string, unknown>,
  target: Record<string, unknown> | null = null,
) {
  const all: Record<string, unknown> = { ...target, ...args };
  if ("startTime" in args && !("endTime" in args)) delete all.endTime;
  if (!("allDay" in args) && TIME.test(String(args.startTime ?? args.endTime)))
    all.allDay = false;
  const newZone = "timeZone" in args;
  return Object.keys(all)
    .filter(
      (name) =>
        !NOTES.has(name) &&
        !(target && IDS.has(name)) &&
        (name !== "timeZone" || newZone),
    )
    .map((name) => {
      const value = isWhen(all[name])
        ? all[name]
        : textOf(
            name,
            all[name],
            all.allDay === true,
            newZone && !(name in args),
          );
      const was = textOf(
        name,
        target?.[name],
        target?.allDay === true,
        newZone,
      );
      return {
        name,
        value,
        before: name in args && was !== value ? was : "",
        long: LONG.has(name),
        markdown: name in args && MARKDOWN.has(name),
        editable: name in args && EDITABLE.has(name),
      };
    })
    .filter(
      ({ name, value, before }) =>
        (value !== "" || before !== "") &&
        !(name === "allDay" && value === "false"),
    )
    .sort((a, b) => place(a.name) - place(b.name));
}

export const editedArgs = (
  args: Record<string, unknown>,
  draft: Record<string, string>,
) => ({
  ...args,
  ...Object.fromEntries(
    Object.entries(draft).map(([name, text]) => [
      name,
      Array.isArray(args[name])
        ? text
            .split(",")
            .map((item) => item.trim())
            .filter(Boolean)
        : text,
    ]),
  ),
});
