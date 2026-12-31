import { beforeEach, expect, test } from "vitest";
import type { AgentEvent } from "@/features/chat/api/socket";
import { useChatStore } from "@/features/chat/state/chatStore";

type EventBody = AgentEvent extends infer E
  ? E extends AgentEvent
    ? Omit<E, "timestamp" | "metadata">
    : never
  : never;

const { act, add, edit, receive, reset } = useChatStore.getState();

const run = () => useChatStore.getState().runs[0];

const said = () =>
  run()?.parts.map((part) => (part.kind === "text" ? part.text : part.name));

function relay(...events: EventBody[]) {
  for (const event of events)
    receive({
      type: "event",
      runId: "run-1",
      eventId: (run()?.lastEventId ?? 0) + 1,
      event: { timestamp: 0, metadata: { agent: "zumi" }, ...event },
    });
}

beforeEach(() => {
  reset();
  add([
    {
      id: "run-1",
      threadId: "thread-1",
      content: [{ type: "text", text: "Hello" }],
      mode: "normal",
      sentAt: "2026-12-23T09:00:00Z",
      state: { status: "sending" },
    },
  ]);
});

test("a reply builds up from its steps and streamed text", () => {
  relay(
    { type: "RUN_STARTED", threadId: "thread-1" },
    { type: "TOOL_CALL_START", toolCallId: "call", toolCallName: "web_search" },
    { type: "TOOL_CALL_RESULT", toolCallId: "call" },
    { type: "TEXT_MESSAGE_START", messageId: "reply" },
    { type: "TEXT_MESSAGE_CONTENT", messageId: "reply", delta: "Good " },
    { type: "TEXT_MESSAGE_CONTENT", messageId: "reply", delta: "morning" },
  );
  expect(run()?.state.status).toBe("running");

  relay(
    { type: "TEXT_MESSAGE_END", messageId: "reply" },
    { type: "RUN_FINISHED" },
  );

  expect(said()).toEqual(["web_search", "Good morning"]);
  expect(run()?.state.status).toBe("answered");
});

test("an event that was already seen changes nothing", () => {
  relay(
    { type: "TEXT_MESSAGE_START", messageId: "reply" },
    { type: "TEXT_MESSAGE_CONTENT", messageId: "reply", delta: "Once" },
  );

  receive({
    type: "event",
    runId: "run-1",
    eventId: 2,
    event: {
      type: "TEXT_MESSAGE_CONTENT",
      messageId: "reply",
      delta: "Once",
      timestamp: 0,
      metadata: { agent: "zumi" },
    },
  });

  expect(said()).toEqual(["Once"]);
});

test("a resumed run drops the text it got halfway", () => {
  relay(
    { type: "TEXT_MESSAGE_START", messageId: "whole" },
    { type: "TEXT_MESSAGE_CONTENT", messageId: "whole", delta: "Kept" },
    { type: "TEXT_MESSAGE_END", messageId: "whole" },
    { type: "TEXT_MESSAGE_START", messageId: "half" },
    { type: "TEXT_MESSAGE_CONTENT", messageId: "half", delta: "Dropp" },
    { type: "CUSTOM", name: "run_resumed" },
  );

  expect(said()).toEqual(["Kept"]);
});

test("a queued message leaves the queue when its run starts", () => {
  relay(
    { type: "RUN_STARTED", threadId: "thread-1" },
    { type: "CUSTOM", name: "run_queued" },
  );
  expect(run()?.state.status).toBe("queued");

  relay({ type: "TEXT_MESSAGE_START", messageId: "reply" });
  expect(run()?.state.status).toBe("running");
});

test("a cancelled message was deleted if it was queued and stopped if it ran", () => {
  relay({ type: "CUSTOM", name: "run_queued" });
  relay({ type: "RUN_FINISHED", outcome: { type: "cancelled" } });
  expect(run()?.state.status).toBe("deleted");

  relay({ type: "RUN_STARTED", threadId: "thread-1" });
  relay({ type: "RUN_FINISHED", outcome: { type: "cancelled" } });
  expect(run()?.state.status).toBe("stopped");
});

test("an edit that came too late is taken back", () => {
  relay({ type: "CUSTOM", name: "run_queued" });
  edit("run-1", [{ type: "text", text: "Hello again" }]);
  expect(run()?.content).toEqual([{ type: "text", text: "Hello again" }]);

  receive({
    type: "error",
    runId: "run-1",
    code: "not_queued",
    message: "Not queued",
  });

  expect(run()).toMatchObject({
    content: [{ type: "text", text: "Hello" }],
    notice: "too_late",
  });
});

test("an edit that went through stays when a later button press comes too late", () => {
  relay({ type: "CUSTOM", name: "run_queued" });
  edit("run-1", [{ type: "text", text: "Hello again" }]);
  act("run-1");

  receive({
    type: "error",
    runId: "run-1",
    code: "not_queued",
    message: "Not queued",
  });

  expect(run()?.content).toEqual([{ type: "text", text: "Hello again" }]);
});

test("a button press that fails leaves the reply going", () => {
  relay({ type: "RUN_STARTED", threadId: "thread-1" });

  receive({
    type: "error",
    runId: "run-1",
    code: "harness_error",
    message: "Bad Gateway",
  });

  expect(run()).toMatchObject({
    state: { status: "running" },
    notice: "not_done",
  });
});

test("a message the service refuses is shown as not sent", () => {
  receive({
    type: "error",
    runId: "run-1",
    code: "harness_error",
    message: "Bad Gateway",
  });

  expect(run()?.state).toEqual({ status: "failed", reason: "not_sent" });
});

test.each([
  ["daily_limit_reached", "You've reached your daily limit of $5.00."],
  ["research_off", "Research is switched off, so I can't do this."],
])("a run refused at its start with %s shows why", (code, message) => {
  receive({ type: "error", runId: "run-1", code, message });

  expect(run()?.state).toEqual({ status: "refused", message });
});

test("a refusal in a finished run's result is no longer read", () => {
  relay(
    { type: "RUN_STARTED", threadId: "thread-1" },
    { type: "RUN_FINISHED", result: JSON.parse('{"refused":"daily_limit"}') },
  );

  expect(run()?.state).toEqual({ status: "answered" });
});
