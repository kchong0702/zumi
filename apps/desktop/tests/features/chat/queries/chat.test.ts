import { MutationObserver } from "@tanstack/react-query";
import { mockIPC } from "@tauri-apps/api/mocks";
import { fetch } from "@tauri-apps/plugin-http";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Approval } from "@/features/chat/api/approvals";
import {
  approvalsQueryOptions,
  saveApprovalModeMutationOptions,
} from "@/features/chat/queries/approvals";
import { sendMessageMutationOptions } from "@/features/chat/queries/chat";
import { experimentsQueryOptions } from "@/features/chat/queries/experiments";
import { messagesQueryOptions } from "@/features/chat/queries/messages";
import { useChatStore } from "@/features/chat/state/chatStore";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { queryClient } from "@/shared/api/queryClient";
import { approvalOf } from "../approval";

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

test.each<[string, Approval["status"][], string | undefined]>([
  ["the one card", ["replaced", "waiting"], "approval-1"],
  ["no card when none waits", ["allowed"], undefined],
  ["no card when two wait", ["waiting", "waiting"], undefined],
])(
  "a message names %s that waits for the user",
  async (_, statuses, waitingFor) => {
    queryClient.setQueryData(
      approvalsQueryOptions("general").queryKey,
      statuses.map((status, index) => ({
        ...approvalOf({ status }),
        id: `approval-${index}`,
      })),
    );

    await ask("yes");

    expect(useChatStore.getState().runs[0]?.waitingFor).toBe(waitingFor);
  },
);

test("a yes answers no card the user couldn't see", async () => {
  queryClient.setQueryData(approvalsQueryOptions("general").queryKey, [
    { ...approvalOf(), card: null },
  ]);
  await ask("yes");

  expect(useChatStore.getState().runs[0]?.waitingFor).toBeUndefined();
});

test("approvals are asked for with the cards the app can draw", async () => {
  await queryClient.fetchQuery(approvalsQueryOptions("general"));

  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining("/api/approvals?threadId=general&limit=50"),
    expect.objectContaining({
      headers: expect.objectContaining({
        "A2UI-Renderer-Capabilities":
          '{"1.0":{"supportedCatalogIds":["zumi-cards"]}}',
      }),
    }),
  );
});

test.each([
  ["approvals", () => queryClient.fetchQuery(approvalsQueryOptions("general"))],
  [
    "experiments",
    () => queryClient.fetchQuery(experimentsQueryOptions("general")),
  ],
])("%s are asked for with each loaded page of messages", async (path, load) => {
  vi.mocked(fetch).mockImplementation(async (url) =>
    Response.json([String(url).includes("before") ? "older" : "newest"]),
  );
  queryClient.setQueryData(messagesQueryOptions("general").queryKey, {
    pages: [[], []],
    pageParams: [null, "2026-12-26T01:00:00Z"],
  });

  expect(await load()).toEqual(["newest", "older"]);
  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining(
      `/api/${path}?threadId=general&limit=50&before=2026-12-26T01%3A00%3A00Z`,
    ),
    expect.anything(),
  );
});

test("a yes sent while Zumi is still working answers no card", async () => {
  queryClient.setQueryData(approvalsQueryOptions("general").queryKey, [
    approvalOf(),
  ]);
  await ask("yes");
  await ask("yes");

  expect(
    useChatStore.getState().runs.map(({ waitingFor }) => waitingFor),
  ).toEqual(["approval-1", undefined]);
});

test("when to ask is saved on its own and shown as saved", async () => {
  const saved = { followUp: "queue", approvals: "always_approve" };
  vi.mocked(fetch).mockResolvedValue(Response.json(saved));

  await new MutationObserver(
    queryClient,
    saveApprovalModeMutationOptions,
  ).mutate("always_approve");

  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining("/api/preferences"),
    expect.objectContaining({
      method: "PUT",
      body: JSON.stringify({ approvals: "always_approve" }),
    }),
  );
  expect(queryClient.getQueryData(preferencesQueryOptions.queryKey)).toEqual(
    saved,
  );
});
