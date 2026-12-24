import { expect, test } from "vitest";
import {
  approvalFields,
  editedArgs,
  textOf,
} from "@/features/chat/lib/approvalFields";

test("the fields come in the order people read them, without the empty ones", () => {
  const fields = approvalFields({
    body: "Hi",
    cc: null,
    threadId: "t-1",
    subject: "Late",
    to: "ali@example.com",
  });

  expect(fields.map(({ name }) => name)).toEqual([
    "to",
    "subject",
    "body",
    "threadId",
  ]);
});

test("an edit keeps what wasn't edited and turns a list back into a list", () => {
  const args = { to: ["ali@example.com"], subject: "Late", threadId: "t-1" };

  expect(
    editedArgs(args, { to: "ali@example.com, mei@example.com ,", subject: "" }),
  ).toEqual({
    to: ["ali@example.com", "mei@example.com"],
    subject: "",
    threadId: "t-1",
  });
});

test("guests show as their addresses, and anything else in full", () => {
  expect(textOf("attendees", [{ email: "mei@example.com" }])).toBe(
    "mei@example.com",
  );
  expect(
    textOf("attendees", [{ email: "mei@example.com", optional: true }]),
  ).toBe('{"email":"mei@example.com","optional":true}');
  expect(textOf("startTime", "tomorrow")).toBe("tomorrow");
});

test("a time shows as it was written, with its offset when it has one", () => {
  const local = textOf("startTime", "2026-12-28T10:00:00");

  expect(local).toContain("10:00");
  expect(textOf("startTime", "2026-12-28T10:00:00-08:00")).toBe(
    `${local} (UTC-08:00)`,
  );
  expect(textOf("startTime", "2026-12-28T10:00:00Z")).toBe(`${local} (UTC)`);
});

test("a whole day event ends on its last day", () => {
  const day = (name: string, date: string) => textOf(name, date, true);

  expect(day("endTime", "2026-12-29")).toBe(day("startTime", "2026-12-28"));
  expect(day("startTime", "2026-12-28")).not.toContain(":");
});

test("a repeating event says how often in words", () => {
  expect(textOf("recurrenceData", ["RRULE:FREQ=WEEKLY;BYDAY=MO"])).toBe(
    "every week on Monday",
  );
  expect(textOf("recurrenceData", ["EXDATE:20261228"])).toBe("EXDATE:20261228");

  const lastFriday = "RRULE:FREQ=MONTHLY;BYDAY=FR;BYSETPOS=-1";
  expect(textOf("recurrenceData", [lastFriday])).toBe(lastFriday);
});

test("a change shows only what differs, and what was emptied", () => {
  const fields = approvalFields(
    { eventId: "e-1", summary: "Lunch", location: "" },
    { summary: "Lunch", location: "Room 1" },
  );

  expect(
    fields.map(({ name, before, value }) => [name, before, value]),
  ).toEqual([
    ["summary", "", "Lunch"],
    ["location", "Room 1", ""],
  ]);
});

test("a whole day event that gets a time shows the time", () => {
  const fields = approvalFields(
    {
      eventId: "e-1",
      startTime: "2026-12-28T10:00:00",
      endTime: "2026-12-28T11:00:00",
    },
    { startTime: "2026-12-28", endTime: "2026-12-29", allDay: true },
  );

  expect(
    fields.map(({ name, before, value }) => [name, before, value]),
  ).toEqual([
    [
      "startTime",
      textOf("startTime", "2026-12-28", true),
      textOf("startTime", "2026-12-28T10:00:00"),
    ],
    [
      "endTime",
      textOf("startTime", "2026-12-28", true),
      textOf("endTime", "2026-12-28T11:00:00"),
    ],
  ]);
});

test("a new time zone shows what the times were before", () => {
  const event = {
    startTime: "2026-12-28T12:00:00+08:00",
    timeZone: "Asia/Singapore",
  };
  const noon = textOf("startTime", "2026-12-28T12:00:00");
  const shown = (args: Record<string, unknown>) =>
    approvalFields(args, event).map(({ name, before, value }) => [
      name,
      before,
      value,
    ]);

  expect(
    shown({ startTime: "2026-12-28T12:00:00", timeZone: "America/New_York" }),
  ).toEqual([
    ["startTime", `${noon} (UTC+08:00)`, noon],
    ["timeZone", "Asia/Singapore", "America/New_York"],
  ]);
  expect(shown({ timeZone: "America/New_York" })).toEqual([
    ["startTime", "", `${noon} (UTC+08:00)`],
    ["timeZone", "Asia/Singapore", "America/New_York"],
  ]);
  expect(shown({ summary: "Lunch" }).map(([name]) => name)).toEqual([
    "summary",
    "startTime",
  ]);
});
