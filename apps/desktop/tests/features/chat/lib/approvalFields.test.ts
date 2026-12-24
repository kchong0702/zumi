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
