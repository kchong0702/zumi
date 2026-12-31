import { MutationObserver } from "@tanstack/react-query";
import { mockIPC } from "@tauri-apps/api/mocks";
import { fetch } from "@tauri-apps/plugin-http";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  messagesQueryOptions,
  sendMessageMutationOptions,
} from "@/features/chat/queries/chat";
import { useChatStore } from "@/features/chat/state/chatStore";
import { queryClient } from "@/shared/api/queryClient";

vi.mock("@tauri-apps/plugin-http");

const ask = (text: string, subject?: string, openNote?: string) =>
  new MutationObserver(queryClient, sendMessageMutationOptions).mutate({
    content: [{ type: "text", text }],
    mode: "deep_research",
    subject,
    openNote,
  });

beforeEach(() => {
  vi.stubGlobal("window", globalThis);
  mockIPC((command) =>
    command === "access_token"
      ? { accessToken: "app-token", expiresIn: 300 }
      : undefined,
  );
  vi.mocked(fetch).mockImplementation(async (_url, init) => {
    if (init?.method !== "POST") return Response.json([]);
    const { kind, subject } = JSON.parse(String(init.body));
    return Response.json({ id: [kind, subject].join(" ").trim() });
  });
});

afterEach(() => {
  useChatStore.getState().reset();
  queryClient.clear();
  vi.unstubAllGlobals();
});

test("each subject has its own chat, apart from the general one and its mode", async () => {
  await ask("Plan my day");
  await ask("What is a pod?", "Kubernetes", "Kubernetes/Pods.md");
  await ask("What is a sync wave?", "ArgoCD");
  await ask("And a node?", "Kubernetes");

  expect(useChatStore.getState().runs).toMatchObject([
    {
      content: [{ type: "text", text: "Plan my day" }],
      threadId: "general",
      mode: "deep_research",
    },
    {
      content: [{ type: "text", text: "What is a pod?" }],
      openNote: "Kubernetes/Pods.md",
      threadId: "note Kubernetes",
      mode: "normal",
    },
    {
      content: [{ type: "text", text: "What is a sync wave?" }],
      threadId: "note ArgoCD",
      mode: "normal",
    },
    {
      content: [{ type: "text", text: "And a node?" }],
      threadId: "note Kubernetes",
      mode: "normal",
    },
  ]);
});

test("a chat's history is read from its thread", async () => {
  await queryClient.fetchInfiniteQuery(messagesQueryOptions("one"));

  expect(fetch).toHaveBeenLastCalledWith(
    expect.stringContaining("/api/threads/one/messages?"),
    expect.anything(),
  );
});
