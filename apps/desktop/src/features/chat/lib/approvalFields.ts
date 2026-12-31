import type { When } from "@/features/schedule";

const ORDER = [
  "to",
  "cc",
  "bcc",
  "subject",
  "summary",
  "startTime",
  "endTime",
  "timeZone",
  "location",
  "attendees",
  "when",
  "timezone",
];

const LONG = new Set(["body", "description", "task"]);

const EDITABLE = new Set([
  "to",
  "cc",
  "bcc",
  "subject",
  "body",
  "summary",
  "location",
  "description",
]);

const TIME = /^(.+T.+?)(Z|[+-]\d{2}:?\d{2})?$/;

const place = (name: string) => {
  const index = ORDER.indexOf(name);
  return index === -1 ? ORDER.length : index;
};

export const approvalFields = (args: Record<string, unknown>) =>
  Object.entries(args)
    .filter(([, value]) => value !== null && value !== "")
    .map(([name, value]) => ({
      name,
      value,
      long: LONG.has(name),
      editable: EDITABLE.has(name),
    }))
    .sort((a, b) => place(a.name) - place(b.name));

export function isWhen(value: unknown): value is When {
  if (typeof value !== "object" || value === null) return false;
  const when = value as Record<string, unknown>;
  if (typeof when.time !== "string") return false;
  if (when.repeats === "once") return typeof when.date === "string";
  if (when.repeats === "monthly") return typeof when.day === "number";
  return when.repeats === "weekly" && Array.isArray(when.days);
}

export function textOf(name: string, value: unknown): string {
  if (Array.isArray(value))
    return value.map((item) => textOf(name, item)).join(", ");
  if (typeof value === "object" && value !== null)
    return "email" in value && Object.keys(value).length === 1
      ? String(value.email)
      : JSON.stringify(value);
  if (name.endsWith("Time") && typeof value === "string") {
    const [, local, offset] = value.match(TIME) ?? [];
    const at = new Date(local ?? value);
    if (!Number.isNaN(at.getTime())) {
      const text = at.toLocaleString([], {
        dateStyle: "full",
        timeStyle: "short",
      });
      return offset ? `${text} (UTC${offset.replace("Z", "")})` : text;
    }
  }
  return String(value);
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
