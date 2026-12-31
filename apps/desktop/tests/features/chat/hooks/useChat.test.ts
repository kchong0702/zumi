import { afterEach, expect, test } from "vitest";
import type { Message } from "@/features/chat/api/chat";
import { conversationOf } from "@/features/chat/hooks/useChat";
import { useChatStore } from "@/features/chat/state/chatStore";

const message = (runId: string, role: Message["role"]): Message => ({
  id: `${runId}-${role}`,
  runId,
  role,
  content: "",
  createdAt: "2026-12-23T09:00:00Z",
});

afterEach(() => useChatStore.getState().reset());

test("a reply follows its own message, and a live run replaces its history", () => {
  useChatStore.getState().add([
    {
      id: "second",
      threadId: "thread-1",
      text: "",
      mode: null,
      sentAt: "2026-12-23T09:00:00Z",
      state: { status: "running" },
    },
  ]);

  const { entries } = conversationOf(
    "thread-1",
    [
      message("first", "user"),
      message("second", "user"),
      message("first", "assistant"),
    ],
    useChatStore.getState().runs,
  );

  expect(
    entries.map((entry) =>
      entry.kind === "run" ? entry.run.id : entry.message.id,
    ),
  ).toEqual(["first-user", "first-assistant", "second"]);
});

test("a chat shows only the live runs of its own thread", () => {
  const run = {
    mode: null,
    sentAt: "2026-12-23T09:00:00Z",
    state: { status: "running" },
  } as const;
  useChatStore.getState().add([
    { ...run, content: [], id: "pods", threadId: "kubernetes" },
    { ...run, content: [], id: "waves", threadId: "argocd" },
  ]);
  const { runs } = useChatStore.getState();

  expect(conversationOf("argocd", [], runs)).toMatchObject({
    entries: [{ run: { id: "waves" } }],
    running: { id: "waves" },
  });
  expect(conversationOf("general", [], runs)).toEqual({
    entries: [],
    running: undefined,
    sending: false,
  });
});
