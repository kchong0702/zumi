// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { fetch } from "@tauri-apps/plugin-http";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import QuizCard from "@/features/chat/components/QuizCard";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";
import "@/i18n";

vi.mock("@tauri-apps/plugin-http", () => ({ fetch: vi.fn() }));

let page: HTMLElement;
let root: Root;

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  queryClient.setQueryData(sessionQueryOptions.queryKey, {
    accessToken: "token",
    expiresAt: Date.now() + 300_000,
  });
  page = document.createElement("div");
  document.body.append(page);
  root = createRoot(page);
  await act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(QuizCard, {
          quiz: {
            id: "quiz-1",
            runId: "run-1",
            topic: "Pods",
            check: false,
            questions: [{ question: "Why pods?", options: [], answer: null }],
            level: null,
          },
        }),
      ),
    ),
  );
});

afterEach(() => {
  act(() => root.unmount());
  page.remove();
  queryClient.clear();
  vi.mocked(fetch).mockReset();
  vi.unstubAllGlobals();
});

test.each([
  [
    402,
    "daily_limit_reached",
    "You've reached your daily limit. You can raise it in Usage, or carry on after it resets.",
  ],
  [502, "answers_not_recorded", "Your answer couldn't be saved. Try again."],
])(
  "an open answer refused with %s says why and stays typed",
  async (status, code, said) => {
    vi.mocked(fetch).mockImplementation(async () =>
      Response.json({ code }, { status }),
    );
    const answer = page.querySelector("textarea");
    await act(async () => {
      Object.getOwnPropertyDescriptor(
        HTMLTextAreaElement.prototype,
        "value",
      )?.set?.call(answer, "To group containers");
      answer?.dispatchEvent(new Event("input", { bubbles: true }));
    });

    await act(async () => {
      page.querySelector("button")?.click();
      await vi.waitFor(() => expect(queryClient.isMutating()).toBe(0));
      await new Promise((resolve) => setTimeout(resolve));
    });

    expect(page.querySelector('[role="alert"]')?.textContent).toBe(said);
    expect(page.querySelector("textarea")?.value).toBe("To group containers");
    expect(page.querySelector("textarea")?.readOnly).toBe(false);
  },
);
