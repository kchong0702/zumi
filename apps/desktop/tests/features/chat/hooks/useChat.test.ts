import { afterEach, expect, test } from "vitest";
import type { Message } from "@/features/chat/api/chat";
import { mergeEntries } from "@/features/chat/hooks/useChat";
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

  const entries = mergeEntries(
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
