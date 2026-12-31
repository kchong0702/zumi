// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { useChatStore } from "@/features/chat";
import type { DeepResearch } from "@/features/research/api/research";
import ResearchPage from "@/features/research/pages/ResearchPage";
import { deepResearchQueryOptions } from "@/features/research/queries/research";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";
import { preferences } from "../../../shared/preferences";

const running: DeepResearch = {
  threadId: "running",
  runId: "run-1",
  status: "running",
  question: "Kamal or Argo CD?",
  elapsedS: 60,
  steps: [{ question: "What does Kamal do?", status: "open" }],
  round: 1,
  maxRounds: 3,
  note: null,
  interruptId: null,
};

const waiting: DeepResearch = {
  ...running,
  threadId: "waiting",
  runId: "run-2",
  status: "awaiting_approval",
  question: "How do sync waves work?",
  round: null,
  maxRounds: null,
  interruptId: "plan-1",
};

let page: HTMLElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  useChatStore.getState().setConnection("connected");
  queryClient.setQueryData(deepResearchQueryOptions.queryKey, [
    running,
    waiting,
  ]);
  page = document.createElement("div");
  root = createRoot(page);
});

afterEach(() => {
  act(() => root.unmount());
  queryClient.clear();
  useChatStore.getState().reset();
  vi.unstubAllGlobals();
});

const show = (...capabilitiesOff: string[]) => {
  queryClient.setQueryData(preferencesQueryOptions.queryKey, {
    ...preferences,
    capabilitiesOff,
  });
  return act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(MemoryRouter, null, createElement(ResearchPage)),
      ),
    ),
  );
};

const start = () =>
  [...page.querySelectorAll("button")].find(
    ({ textContent }) => textContent === "Start",
  );

const press = (name: string) =>
  act(async () =>
    [...page.querySelectorAll("button")]
      .find(({ textContent }) => textContent === name)
      ?.click(),
  );

const change = () =>
  page.querySelector<HTMLInputElement>(
    'input[aria-label="What should change?"]',
  );

const list = (research: DeepResearch) =>
  act(async () => {
    queryClient.setQueryData(deepResearchQueryOptions.queryKey, [research]);
    await new Promise((resolve) => setTimeout(resolve));
  });

const question = () =>
  page.querySelector('textarea[aria-label="Research question"]');

test("with Research on a question can be asked and a plan started", async () => {
  await show();

  expect(question()).not.toBeNull();
  expect(start()?.disabled).toBe(false);
  expect(page.textContent).not.toContain("Research is off.");
});

test("with Research off nothing can be started, and what runs stays listed", async () => {
  await show("research");

  expect(question()).toBeNull();
  expect(start()?.disabled).toBe(true);
  expect(page.textContent).toContain(
    "Research is off. Turn it on to use this.",
  );
  expect(page.textContent).toContain("Kamal or Argo CD?");
  expect(page.textContent).toContain("How do sync waves work?");
});

test("a change the daily limit refuses stays typed, with the reply, on a plan that still waits", async () => {
  const reply =
    "You've reached your daily limit of $5.00. You can raise it in Usage, or carry on after it resets.";
  await show();
  await list(waiting);
  await press("View plan");
  await press("Edit plan");
  await act(async () => {
    const input = change();
    Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      "value",
    )?.set?.call(input, "Also cover backups");
    input?.dispatchEvent(new Event("input", { bubbles: true }));
  });

  await act(async () =>
    useChatStore.getState().add([
      {
        id: "decision",
        threadId: "waiting",
        content: [],
        mode: null,
        answer: {
          interruptId: "plan-1",
          decision: { type: "edit", change: "Also cover backups" },
        },
        sentAt: "2026-12-26T09:00:00Z",
        state: { status: "sending" },
      },
    ]),
  );
  await list({
    ...waiting,
    runId: "decision",
    status: "running",
    interruptId: null,
  });
  expect(change()).toBeNull();

  const event = { timestamp: 0, metadata: { agent: "sothoth" } };
  await act(async () =>
    [
      { ...event, type: "TEXT_MESSAGE_START", messageId: "m" } as const,
      {
        ...event,
        type: "TEXT_MESSAGE_CONTENT",
        messageId: "m",
        delta: reply,
      } as const,
      { ...event, type: "TEXT_MESSAGE_END", messageId: "m" } as const,
      {
        ...event,
        type: "RUN_FINISHED",
        outcome: { type: "interrupt" },
        result: { refused: "daily_limit" },
      } as const,
    ].forEach((sent, index) =>
      useChatStore.getState().receive({
        type: "event",
        runId: "decision",
        eventId: index + 1,
        event: sent,
      }),
    ),
  );
  await list(waiting);

  expect(page.querySelector('[role="alert"]')?.textContent).toBe(reply);
  expect(change()?.value).toBe("Also cover backups");
  expect(start()?.disabled).toBe(false);

  await list({ ...waiting, interruptId: "plan-2" });
  expect(change()).toBeNull();
});
