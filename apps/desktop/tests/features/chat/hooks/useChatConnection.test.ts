// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { fetch } from "@tauri-apps/plugin-http";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { AskBox, useChatConnection, useChatStore } from "@/features/chat";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";
import "@/i18n";
import { preferences } from "../../../shared/preferences";
import { usageOf } from "../../../shared/usage";

vi.mock("@tauri-apps/plugin-http", () => ({ fetch: vi.fn() }));

function Chat() {
  useChatConnection();
  return createElement(AskBox, { variant: "chat" });
}

afterEach(() => {
  queryClient.clear();
  vi.unstubAllGlobals();
});

test("the box warns as soon as the reply that nears the daily limit ends", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("WebSocket", EventTarget);
  queryClient.setQueryData(sessionQueryOptions.queryKey, {
    accessToken: "token",
    expiresAt: Date.now() + 300_000,
  });
  let spent = 1;
  vi.mocked(fetch).mockImplementation(async (url) =>
    Response.json(
      String(url).endsWith("/api/usage") ? usageOf(spent) : preferences,
    ),
  );
  const page = document.createElement("div");
  const root = createRoot(page);
  await act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(MemoryRouter, null, createElement(Chat)),
      ),
    ),
  );
  await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0));

  await act(async () =>
    useChatStore.getState().add([
      {
        id: "run-1",
        threadId: "general",
        content: [{ type: "text", text: "Plan my day" }],
        mode: "normal",
        sentAt: "2026-12-26T08:00:00Z",
        state: { status: "running" },
      },
    ]),
  );
  spent = 4.2;
  expect(page.textContent).not.toContain("You've used");

  await act(async () => {
    useChatStore.getState().receive({
      type: "event",
      runId: "run-1",
      eventId: 1,
      event: {
        type: "RUN_FINISHED",
        timestamp: 0,
        metadata: { agent: "zumi" },
      },
    });
  });
  await act(async () => {
    await vi.waitFor(() =>
      expect(page.textContent).toContain("You've used 84%"),
    );
  });

  act(() => root.unmount());
});
