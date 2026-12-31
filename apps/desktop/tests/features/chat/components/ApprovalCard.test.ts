// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Approval, ProviderRequest } from "@/features/chat/api/approvals";
import ApprovalSurface from "@/features/chat/components/ApprovalSurface";
import { useChatStore } from "@/features/chat/state/chatStore";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";
import { approvalOf } from "../approval";

const email = {
  args: {
    body: "Running 15 minutes late.",
    subject: "Late",
    to: ["ali@example.com", "mei@example.com"],
    replyToMessageId: "m-1",
  },
};

let page: HTMLElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  page = document.body.appendChild(document.createElement("div"));
  root = createRoot(page);
});

afterEach(() => {
  act(() => root.unmount());
  page.remove();
  useChatStore.getState().reset();
  vi.unstubAllGlobals();
});

function render(approval: Approval) {
  act(() =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(ApprovalSurface, { approval }),
      ),
    ),
  );
  return page.innerHTML;
}

const show = (
  details: Parameters<typeof approvalOf>[0] = {},
  answers?: Parameters<typeof approvalOf>[1],
) => render(approvalOf({ ...email, ...details }, answers));

const answer = (name: string, context = {}) => ({ event: { name, context } });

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

test("a card says what to know about the action, until it is turned down", () => {
  const reason = "It also goes to Mei, whom you didn't name.";

  expect(show({ reason })).toContain("It also goes to Mei");
  expect(show({ reason, status: "auto" })).toContain("It also goes to Mei");
  expect(show({ reason, status: "denied" })).not.toContain(
    "It also goes to Mei",
  );
});

test("an action that asks every time can't be always allowed", () => {
  const html = show(
    {
      tool: "delete_schedule",
      args: { id: "job-1" },
      target: { task: "Morning brief", when: "Every weekday at 08:00" },
    },
    { allow: answer("allow"), deny: answer("deny") },
  );

  expect(html).toContain("Delete this job?");
  expect(html).toContain("Morning brief");
  expect(html).not.toContain("job-1");
  expect(buttons(html)).toEqual(["Allow once", "Deny"]);
});

const review = {
  summary: "Review",
  startTime: "2026-12-28T12:00:00",
  endTime: "2026-12-28T13:00:00",
  allDay: false,
  location: null,
  attendees: ["ali@example.com"],
  oneOfSeries: true,
  link: "https://calendar.google.com/review",
};

test("a change to an event shows the event, and what changes before and after", () => {
  const html = show({
    tool: "google_calendar_update_event",
    args: { eventId: "e-1", startTime: "2026-12-28T14:00:00" },
    target: review,
  });

  expect(html).toContain("Change this event?");
  expect(html).toMatch(/Title<\/dt><dd>Review/);
  expect(html).toMatch(/<s[^>]*>[^<]*12:00[^<]*<\/s>[^<]*2:00/);
  expect(html).toMatch(/Guests<\/dt><dd>ali@example.com/);
  expect(html).toContain("It stays as long as it is now.");
  expect(html).toContain("This is one date of a repeating event.");
  expect(html).toContain("Google emails the guests about it.");
  expect(html).toContain('href="https://calendar.google.com/review"');
  expect(html).not.toMatch(/e-1|Ends/);
});

test("a forwarded email shows apart from what the user adds", () => {
  const html = show({
    tool: "gmail_forward",
    args: { messageId: "m-1", to: ["mei@example.com"], forwardText: "**FYI**" },
    target: {
      from: "ali@example.com",
      subject: "Report",
      body: "Here **it** is.",
      attachments: ["report.pdf"],
      shortened: true,
    },
  });
  const [added, original] = html.split("The email you're forwarding");

  expect(added).toMatch(/To<\/dt><dd>mei@example.com/);
  expect(added).toContain("<strong>FYI</strong>");
  expect(original).toMatch(/From<\/dt><dd>ali@example.com/);
  expect(original).toMatch(/Files<\/dt><dd>report.pdf/);
  expect(original).toContain("Here **it** is.");
  expect(original).toContain("Only the start is shown here.");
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
  ["auto", "Done without asking", true],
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

const question = {
  provider: "Google",
  title: "Allow Zumi to send this email?",
  message: "**To** ali@example.com",
};

const choices = [
  { label: "Allow this time", kind: "once", choose: answer("choose") },
  { label: "Always for this tool", kind: "always", choose: answer("choose") },
  { label: "Don't allow", kind: "deny", choose: answer("choose") },
];

test("the provider's own question replaces the buttons with its choices", () => {
  const html = show({ question }, { choices });

  expect(html).toContain("Running 15 minutes late.");
  expect(html).toContain("Google asks too");
  expect(html).toContain("Allow Zumi to send this email?");
  expect(html).toContain("<strong>To</strong> ali@example.com");
  expect(buttons(html)).toEqual([
    "Allow this time",
    "Always for this tool",
    "Don't allow",
  ]);
});

test("an answered question no longer shows", () => {
  const html = show({ question, status: "allowed" });

  expect(html).toMatch(/Why<\/dt><dd>Client/);
  expect(html).toMatch(/Copies<\/dt><dd>2/);
  expect(html).toMatch(/Tell them<\/dt><dd>Empty/);
  expect(html).toMatch(/Scope<\/dt><dd>Every time/);
  expect(html).not.toContain("accounts.google.com");
  expect(buttons(html)).toEqual([]);
});

test("arguments named like the card's own bindings are only shown", () => {
  const html = show({
    tool: "notion_archive",
    args: { "@path": "/tool", "@call": "formatString" },
  });

  expect(html).toMatch(/@path<\/dt><dd>\/tool/);
  expect(html).toMatch(/@call<\/dt><dd>formatString/);
});

test.each([
  { component: "PlanCard" },
  { "@catalogId": "other-cards" },
  { args: undefined },
])("a card this version doesn't know says to update: %o", (changes) => {
  const approval = approvalOf();
  Object.assign(approval.card?.createSurface.components?.[0] ?? {}, changes);

  expect(render(approval)).toContain("Update the app to see it.");
});

test("a card the backend left out says to update", () => {
  expect(render({ ...approvalOf(), card: null })).toContain(
    "Update the app to see it.",
  );
});

const click = (name: string) =>
  act(() =>
    [...page.querySelectorAll("button")]
      .find(({ textContent }) => textContent === name)
      ?.click(),
  );

const type = (text: string) =>
  act(() => {
    const body = [...page.querySelectorAll("textarea")].at(-1);
    if (!body) return;
    Object.getOwnPropertyDescriptor(
      HTMLTextAreaElement.prototype,
      "value",
    )?.set?.call(body, text);
    body.dispatchEvent(new Event("input", { bubbles: true }));
  });

const decided = () =>
  useChatStore.getState().runs.map(({ threadId, approval }) => ({
    threadId,
    ...approval,
  }));

test.each([
  ["Allow once", { type: "allow" }],
  ["Always allow", { type: "always_allow", tool: "gmail_send_message" }],
  ["Deny", { type: "deny" }],
])("%s answers the card's own action", (name, decision) => {
  useChatStore.setState({ connection: "connected" });
  show();

  click(name);

  expect(decided()).toEqual([
    { threadId: "general", interruptId: "approval-1", decision },
  ]);
});

test("an edit sends every argument, with the user's changes", () => {
  useChatStore.setState({ connection: "connected" });
  show();

  click("Edit");
  type("Ten minutes late.");
  click("Allow with changes");

  expect(decided()).toEqual([
    {
      threadId: "general",
      interruptId: "approval-1",
      decision: {
        type: "edit",
        args: { ...email.args, body: "Ten minutes late." },
      },
    },
  ]);
});

test("what the user typed stays when the card changes meanwhile", () => {
  useChatStore.setState({ connection: "connected" });
  show();
  click("Edit");
  type("Ten minutes late.");

  show({}, { edit: answer("edit"), deny: answer("deny") });
  const typed = [...page.querySelectorAll("textarea")].at(-1)?.value;
  click("Cancel");

  expect(typed).toBe("Ten minutes late.");
  expect(buttons(page.innerHTML)).toEqual(["Edit", "Deny"]);
});

test("a choice sends the provider's own value", () => {
  useChatStore.setState({ connection: "connected" });
  show(
    { question },
    {
      choices: [
        {
          label: "Allow this time",
          kind: "once",
          choose: answer("choose", { choice: "ALLOW_ONCE" }),
        },
      ],
    },
  );

  click("Allow this time");

  expect(decided()).toMatchObject([
    { decision: { type: "choose", choice: "ALLOW_ONCE" } },
  ]);
});
