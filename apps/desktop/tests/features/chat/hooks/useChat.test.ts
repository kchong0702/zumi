import { afterEach, expect, test } from "vitest";
import type { Message } from "@/features/chat/api/chat";
import type { Quiz } from "@/features/chat/api/quizzes";
import { conversationOf } from "@/features/chat/hooks/useChat";
import { useChatStore } from "@/features/chat/state/chatStore";

const message = (runId: string, role: Message["role"]): Message => ({
  id: `${runId}-${role}`,
  runId,
  role,
  content: "",
  createdAt: "2026-12-23T09:00:00Z",
});

const quiz = (runId: string): Quiz => ({
  id: `${runId}-quiz`,
  runId,
  topic: "Pods",
  check: false,
  questions: [],
  level: null,
});

afterEach(() => useChatStore.getState().reset());

test("a reply and its quiz follow their own message, and a live run replaces its history", () => {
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
    [quiz("second"), quiz("first"), quiz("not-loaded")],
  );

  expect(
    entries.map((entry) => {
      if (entry.kind === "quiz") return entry.quiz.id;
      return entry.kind === "run" ? entry.run.id : entry.message.id;
    }),
  ).toEqual([
    "first-user",
    "first-assistant",
    "first-quiz",
    "second",
    "second-quiz",
  ]);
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

  expect(conversationOf("argocd", [], runs, [])).toMatchObject({
    entries: [{ run: { id: "waves" } }],
    running: { id: "waves" },
  });
  expect(conversationOf("general", [], runs, [])).toEqual({
    entries: [],
    running: undefined,
    sending: false,
  });
});
