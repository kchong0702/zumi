import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { Approval, ProviderRequest } from "@/features/chat/api/approvals";
import ApprovalCard from "@/features/chat/components/ApprovalCard";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";

const email: Approval = {
  id: "approval-1",
  runId: "run-1",
  threadId: "general",
  tool: "gmail_send_message",
  args: {
    body: "Running 15 minutes late.",
    subject: "Late",
    to: ["ali@example.com", "mei@example.com"],
    replyToMessageId: "m-1",
  },
  details: null,
  question: null,
  canAlwaysAllow: true,
  status: "waiting",
};

const show = (changes: Partial<Approval> = {}) =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(ApprovalCard, { approval: { ...email, ...changes } }),
    ),
  );

const buttons = (html: string) =>
  [...html.matchAll(/<button[^>]*>(.*?)<\/button>/g)].map(([, label]) => label);

test("a waiting email shows everything it would send and what the user can answer", () => {
  const html = show();

  expect(html).toContain("Send this email?");
  expect(html).toMatch(/To<\/dt><dd>ali@example.com, mei@example.com/);
  expect(html).toContain("Running 15 minutes late.");
  expect(html).toMatch(/reply to message id<\/dt><dd>m-1/);
  expect(buttons(html)).toEqual(["Allow once", "Always allow", "Edit", "Deny"]);
});

test("deleting a job names the job and can't be always allowed", () => {
  const html = show({
    tool: "delete_schedule",
    args: { id: "job-1" },
    details: "Morning brief\nEvery weekday at 08:00",
    canAlwaysAllow: false,
  });

  expect(html).toContain("Delete this job?");
  expect(html).toContain("Morning brief");
  expect(html).not.toContain("job-1");
  expect(buttons(html)).toEqual(["Allow once", "Deny"]);
});

test("a new job says when it runs in words, whatever the time looks like", () => {
  const task = (when: unknown) =>
    show({ tool: "create_schedule", args: { task: "Brief me", when } });

  expect(task({ repeats: "monthly", day: 3, time: "08:00" })).not.toContain(
    "repeats",
  );
  expect(task({ repeats: "sometimes" })).toContain("sometimes");
});

test("a tool the app has no words for is still shown with all it would do", () => {
  const html = show({ tool: "notion_archive", args: { page_id: "p-1" } });

  expect(html).toContain("Let Zumi do “notion archive”?");
  expect(html).toMatch(/page id<\/dt><dd>p-1/);
});

test.each<[Approval["status"], string, boolean]>([
  ["auto", "you had already said yes", true],
  ["always", "you always allow this", true],
  ["allowed", "You allowed this", true],
  ["denied", "You said no", false],
  ["replaced", "you sent a new message", false],
  ["expired", "it waited too long", false],
])("an action that is %s says so and asks nothing", (status, text, sent) => {
  const html = show({ status });

  expect(html).toContain(text);
  expect(html.includes("Running 15 minutes late.")).toBe(sent);
  expect(buttons(html)).toEqual([]);
});

test("the buttons wait until Zumi is connected", () => {
  expect(show().match(/disabled=""/g)).toHaveLength(4);
});

test("an email's text shows as text", () => {
  expect(show({ args: { body: "<img src=x>" } })).not.toContain("<img");
});

const question: Approval["question"] = {
  provider: "Google",
  title: "Allow Zumi to send this email?",
  message: "**To** ali@example.com",
  choices: [
    { value: "ALLOW_ONCE", label: "Allow this time", kind: "once" },
    {
      value: "ALLOW_TOOL_ALWAYS",
      label: "Always for this tool",
      kind: "always",
    },
    { value: "DENY_ONCE", label: "Don't allow", kind: "deny" },
  ],
};

test("the provider's own question replaces the buttons with its choices", () => {
  const html = show({ question, canAlwaysAllow: false });

  expect(html).toContain("Running 15 minutes late.");
  expect(html).toContain("Google asks too");
  expect(html).toContain("Allow Zumi to send this email?");
  expect(html).toContain("<strong>To</strong> ali@example.com");
  expect(buttons(html)).toEqual([
    "Allow this time",
    "Always for this tool",
    "Don&#x27;t allow",
  ]);
});

test("an answered question no longer shows", () => {
  const html = show({ question, canAlwaysAllow: false, status: "allowed" });

  expect(html).toMatch(/Why<\/dt><dd>Client/);
  expect(html).toMatch(/Copies<\/dt><dd>2/);
  expect(html).toMatch(/Tell them<\/dt><dd>Empty/);
  expect(html).toMatch(/Scope<\/dt><dd>Every time/);
  expect(html).not.toContain("accounts.google.com");
  expect(buttons(html)).toEqual([]);
});
