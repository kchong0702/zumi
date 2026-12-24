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

test("an edited message never goes out with its old formatted copy", () => {
  const args = { body: "Late", htmlBody: "<p>Late</p>", subject: "Hi" };
  const sent = (draft: Record<string, string>) =>
    JSON.parse(JSON.stringify(editedArgs(args, draft)));

  expect(sent({ body: "On my way", subject: "Hi" })).toEqual({
    body: "On my way",
    subject: "Hi",
  });
  expect(sent({ body: "Late", subject: "Hello" })).toEqual({
    ...args,
    subject: "Hello",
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
