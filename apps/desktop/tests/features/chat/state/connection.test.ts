import { mockIPC } from "@tauri-apps/api/mocks";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { useChatStore } from "@/features/chat/state/chatStore";
import {
  cancelResearch,
  connect,
  decideApproval,
  decidePlan,
  editQueued,
  followUnanswered,
  sendMessage,
} from "@/features/chat/state/connection";
import { filePart } from "@/features/chat/lib/attachments";
import { queryClient } from "@/shared/api/queryClient";

class ServerSocket extends EventTarget {
  static opened: ServerSocket[] = [];
  readyState = 0;
  received: Record<string, unknown>[] = [];

  constructor() {
    super();
    ServerSocket.opened.push(this);
  }

  send(data: string) {
    this.received.push(JSON.parse(data));
  }

  close() {
    this.readyState = 3;
  }

  accept() {
    this.readyState = 1;
    this.dispatchEvent(new Event("open"));
  }

  drop() {
    this.readyState = 3;
    this.dispatchEvent(new CloseEvent("close", { code: 1006 }));
  }

  say(message: unknown) {
    this.dispatchEvent(
      new MessageEvent("message", { data: JSON.stringify(message) }),
    );
  }
}

let disconnect: () => void;
let issued = 0;

async function ready(count: number) {
  await vi.waitFor(
    () => expect(ServerSocket.opened).toHaveLength(count),
    2_000,
  );
  const socket = ServerSocket.opened[count - 1];
  if (!socket) throw new Error("No socket was opened");
  socket.accept();
  await vi.waitFor(() => expect(socket.received).toHaveLength(1));
  socket.say({ type: "ready" });
  return socket;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("window", globalThis);
  vi.stubGlobal("WebSocket", ServerSocket);
  mockIPC((command) => {
    if (command !== "access_token") return;
    issued += 1;
    return { accessToken: `token-${issued}`, expiresIn: 300 };
  });
  disconnect = connect();
});

afterEach(() => {
  disconnect();
  ServerSocket.opened = [];
  issued = 0;
  queryClient.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("the socket signs in first and again a minute before its token expires", async () => {
  const socket = await ready(1);
  expect(socket.received).toEqual([{ type: "auth", token: "token-1" }]);

  await vi.advanceTimersByTimeAsync(230_000);
  expect(socket.received).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(10_000);

  expect(socket.received.at(-1)).toEqual({ type: "auth", token: "token-2" });
});

test("a dropped socket comes back and picks up each run where it stopped", async () => {
  const first = await ready(1);
  sendMessage("thread-1", [{ type: "text", text: "Hello" }], "research");
  const sent = first.received.at(-1);
  expect(sent).toMatchObject({
    type: "message",
    content: [{ type: "text", text: "Hello" }],
    threadId: "thread-1",
    mode: "research",
  });
  first.say({
    type: "event",
    runId: sent?.id,
    eventId: 7,
    event: {
      type: "RUN_STARTED",
      threadId: "thread-1",
      timestamp: 0,
      metadata: { agent: "zumi" },
    },
  });

  first.drop();
  expect(useChatStore.getState().connection).toBe("reconnecting");
  const second = await ready(2);

  expect(useChatStore.getState().connection).toBe("connected");
  expect(second.received.slice(1)).toEqual([
    { type: "resume", runId: sent?.id, lastEventId: 7 },
  ]);
});

test("a message written while offline is sent once the socket is ready", async () => {
  sendMessage("thread-1", [{ type: "text", text: "Hello" }], "normal");

  const socket = await ready(1);

  expect(socket.received.map(({ type }) => type)).toEqual(["auth", "message"]);
});

test("a message and its edit carry their text, picture and file as content parts", async () => {
  const socket = await ready(1);
  const cat = filePart("cat.png", "a".repeat(64), "image/png");
  const slides = filePart("slides.pdf", "b".repeat(64), "application/pdf");

  sendMessage(
    "thread-1",
    [{ type: "text", text: "What is this?" }, cat, slides],
    "normal",
  );
  const sent = socket.received.at(-1);
  editQueued(String(sent?.id), [{ type: "text", text: "And this?" }, slides]);

  expect(socket.received.slice(-2)).toMatchObject([
    {
      type: "message",
      content: [
        { type: "text", text: "What is this?" },
        {
          type: "image",
          source: {
            type: "file",
            value: "a".repeat(64),
            provider: "zumi",
            mimeType: "image/png",
          },
          metadata: { filename: "cat.png" },
        },
        slides,
      ],
    },
    {
      type: "edit",
      runId: sent?.id,
      content: [{ type: "text", text: "And this?" }, slides],
    },
  ]);
});

test("a message in a subject's chat is sent again with the open note", async () => {
  sendMessage(
    "thread-2",
    [{ type: "text", text: "What is a pod?" }],
    "normal",
    "Kubernetes/Pods.md",
  );
  const first = await ready(1);
  const sent = first.received.at(-1);
  expect(sent).toMatchObject({
    threadId: "thread-2",
    openNote: "Kubernetes/Pods.md",
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  });

  first.drop();
  const second = await ready(2);

  expect(second.received.slice(1)).toEqual([sent]);
});

test("every message left without a reply is followed from its start", async () => {
  const socket = await ready(1);
  const message = {
    content: "",
    scheduled: false,
    createdAt: "2026-12-23T09:00:00Z",
  };

  followUnanswered("thread-1", [
    { ...message, id: "1", runId: "old", role: "user" },
    { ...message, id: "2", runId: "old", role: "assistant" },
    { ...message, id: "3", runId: "skipped", role: "user" },
    { ...message, id: "4", runId: "sent now", role: "user" },
    { ...message, id: "5", runId: "sent now", role: "assistant" },
    { ...message, id: "6", runId: "new", role: "user" },
    { ...message, id: "7", runId: "job", role: "user", scheduled: true },
  ]);

  expect(socket.received.slice(1)).toEqual([
    { type: "resume", runId: "skipped", lastEventId: 0 },
    { type: "resume", runId: "new", lastEventId: 0 },
  ]);
});

test("a decision on a plan is sent again until its run starts, then followed", async () => {
  decidePlan("research-1", "plan-1", { type: "edit", change: "Add backups" });

  const first = await ready(1);
  const sent = first.received.at(-1);
  expect(sent).toEqual({
    type: "decide_plan",
    id: expect.any(String),
    threadId: "research-1",
    interruptId: "plan-1",
    decision: { type: "edit", change: "Add backups" },
  });
  first.drop();
  const second = await ready(2);
  expect(second.received.slice(1)).toEqual([sent]);
  second.say({
    type: "event",
    runId: sent?.id,
    eventId: 3,
    event: {
      type: "RUN_STARTED",
      threadId: "research-1",
      timestamp: 0,
      metadata: { agent: "sothoth" },
    },
  });
  second.drop();
  const third = await ready(3);

  expect(third.received.slice(1)).toEqual([
    { type: "resume", runId: sent?.id, lastEventId: 3 },
  ]);
});

test("research started before the app restarted can be stopped, and says so when it can't", async () => {
  const socket = await ready(1);

  cancelResearch("research-1", "run-1");
  expect(socket.received.at(-1)).toEqual({ type: "cancel", runId: "run-1" });
  socket.say({
    type: "error",
    runId: "run-1",
    code: "harness_error",
    message: "Bad Gateway",
  });

  expect(useChatStore.getState().runs).toMatchObject([
    { id: "run-1", state: { status: "running" }, notice: "not_done" },
  ]);
});

test("an answer to an action names it, and so does a message sent while it waits", async () => {
  const socket = await ready(1);
  decideApproval("thread-1", "approval-1", {
    type: "edit",
    args: { to: "ali@example.com" },
  });
  expect(socket.received.at(-1)).toMatchObject({
    type: "decide_approval",
    threadId: "thread-1",
    interruptId: "approval-1",
    decision: { type: "edit", args: { to: "ali@example.com" } },
  });

  sendMessage(
    "thread-1",
    [{ type: "text", text: "yes" }],
    "normal",
    undefined,
    "approval-1",
  );
  expect(socket.received.at(-1)).toMatchObject({
    type: "message",
    content: [{ type: "text", text: "yes" }],
    interruptId: "approval-1",
  });
});

test("a reply Zumi starts on its own shows as it arrives and resumes after a drop", async () => {
  const first = await ready(1);
  const says = (eventId: number, event: object) =>
    first.say({
      type: "event",
      runId: "wake-1",
      eventId,
      event: { timestamp: 0, metadata: { agent: "zumi" }, ...event },
    });

  says(1, { type: "RUN_STARTED", threadId: "thread-1" });
  says(2, { type: "TEXT_MESSAGE_START", messageId: "reply" });
  says(3, {
    type: "TEXT_MESSAGE_CONTENT",
    messageId: "reply",
    delta: "Your research is done",
  });

  expect(useChatStore.getState().runs).toMatchObject([
    {
      id: "wake-1",
      threadId: "thread-1",
      state: { status: "running" },
      parts: [{ kind: "text", text: "Your research is done" }],
    },
  ]);
  first.drop();
  const second = await ready(2);

  expect(second.received.slice(1)).toEqual([
    { type: "resume", runId: "wake-1", lastEventId: 3 },
  ]);
});

test("events of a run the app never saw start change nothing", async () => {
  const socket = await ready(1);

  socket.say({
    type: "event",
    runId: "other",
    eventId: 9,
    event: { type: "RUN_FINISHED", timestamp: 0, metadata: { agent: "zumi" } },
  });

  expect(useChatStore.getState().runs).toEqual([]);
});
