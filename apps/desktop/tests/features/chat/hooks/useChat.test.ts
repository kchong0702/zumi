import { afterEach, expect, test } from "vitest";
import type { Message } from "@/features/chat/api/chat";
import type { Experiment } from "@/features/chat/api/experiments";
import type { Quiz } from "@/features/chat/api/quizzes";
import { conversationOf } from "@/features/chat/hooks/useChat";
import { useChatStore } from "@/features/chat/state/chatStore";
import { approvalOf } from "../approval";

const message = (runId: string, role: Message["role"]): Message => ({
  id: `${runId}-${role}`,
  runId,
  role,
  content: "",
  scheduled: false,
  createdAt: "2026-12-23T09:00:00Z",
});

const experiment = (runId: string): Experiment => ({
  runId,
  name: `${runId}-experiment`,
  claim: "",
  prediction: { metric: "accuracy", operator: ">=", threshold: "0.8" },
  run: null,
  verdict: null,
  result: {},
  durationMs: null,
  codePath: null,
});

const quiz = (runId: string): Quiz => ({
  id: `${runId}-quiz`,
  runId,
  topic: "Pods",
  check: false,
  questions: [],
  level: null,
});

const approval = (runId: string) => ({
  ...approvalOf(),
  id: `${runId}-approval`,
  runId,
});

afterEach(() => useChatStore.getState().reset());

test("a reply, its experiment, its quiz and its approval follow their own message, a live run replaces its history, and what still waits always shows", () => {
  useChatStore.getState().add([
    {
      id: "second",
      threadId: "thread-1",
      content: [{ type: "text", text: "Hello" }],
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
    [experiment("second"), experiment("first"), experiment("not-loaded")],
    [quiz("second"), quiz("first"), quiz("not-loaded")],
    [
      approval("second"),
      approval("first"),
      { ...approval("settled"), status: "allowed" as const },
      approval("not-loaded"),
    ],
  );

  expect(
    entries.map((entry) => {
      if (entry.kind === "experiment") return entry.experiment.name;
      if (entry.kind === "quiz") return entry.quiz.id;
      if (entry.kind === "approval") return entry.approval.id;
      return entry.kind === "run" ? entry.run.id : entry.message.id;
    }),
  ).toEqual([
    "first-user",
    "first-assistant",
    "first-experiment",
    "first-quiz",
    "first-approval",
    "second",
    "second-experiment",
    "second-quiz",
    "second-approval",
    "not-loaded-approval",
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

  expect(conversationOf("argocd", [], runs, [], [], [])).toMatchObject({
    entries: [{ run: { id: "waves" } }],
    running: { id: "waves" },
  });
  expect(conversationOf("general", [], runs, [], [], [])).toEqual({
    entries: [],
    running: undefined,
    sending: false,
  });
});

test("a run the user started on another device shows the message it answers", () => {
  useChatStore.getState().add([
    {
      id: "other-device",
      threadId: "thread-1",
      content: [],
      mode: null,
      sentAt: "2026-12-23T09:05:00Z",
      state: { status: "queued" },
    },
  ]);

  const { entries } = conversationOf(
    "thread-1",
    [{ ...message("other-device", "user"), content: "Plan my day" }],
    useChatStore.getState().runs,
    [],
    [],
    [],
  );

  expect(entries).toMatchObject([
    {
      kind: "run",
      run: {
        content: [{ type: "text", text: "Plan my day" }],
        sentAt: "2026-12-23T09:00:00Z",
        state: { status: "queued" },
      },
    },
  ]);
});
