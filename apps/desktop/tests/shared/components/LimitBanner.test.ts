// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { fetch } from "@tauri-apps/plugin-http";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";
import { usageQueryOptions } from "@/shared/api/usage";
import LimitBanner from "@/shared/components/LimitBanner";
import "@/i18n";
import { preferences } from "../preferences";
import { usageOf } from "../usage";

vi.mock("@tauri-apps/plugin-http", () => ({ fetch: vi.fn() }));

let page: HTMLElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubEnv("TZ", "Asia/Singapore");
  queryClient.setQueryData(sessionQueryOptions.queryKey, {
    accessToken: "token",
    expiresAt: Date.now() + 300_000,
  });
  queryClient.setQueryData(preferencesQueryOptions.queryKey, preferences);
  page = document.createElement("div");
  root = createRoot(page);
});

afterEach(() => {
  act(() => root.unmount());
  queryClient.clear();
  vi.mocked(fetch).mockReset();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const render = () =>
  act(async () => {
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(MemoryRouter, null, createElement(LimitBanner)),
      ),
    );
    await new Promise((resolve) => setTimeout(resolve));
  });

const show = async (cost: number, day?: string) => {
  queryClient.setQueryData(usageQueryOptions.queryKey, usageOf(cost, day));
  await render();
  return page.textContent;
};

const link = () => page.querySelector("a");

const closeButton = () => page.querySelector("button");

const close = () => act(async () => closeButton()?.click());

test("below 80% of the daily limit there is no banner", async () => {
  expect(await show(3.99)).toBe("");
});

test("from 80% it says how much is used and when it resets, and opens the Usage page", async () => {
  expect(await show(4)).toContain("You've used 80% of today's $5.00 limit");
  expect(await show(4.2)).toMatch(
    /You've used 84% of today's \$5\.00 limit · Resets at 0?8:00/,
  );
  expect(link()?.textContent).toBe("View usage");
  expect(link()?.getAttribute("href")).toBe("/usage");
});

test("just under the limit it doesn't say 100%", async () => {
  expect(await show(4.999)).toContain("You've used 99% of");
});

test.each([5, 5.4])(
  "at $%s of $5 it says the limit is reached, opens the limits and can't be closed",
  async (cost) => {
    expect(await show(cost)).toContain("You've reached today's $5.00 limit");
    expect(link()?.textContent).toBe("Raise limit");
    expect(link()?.getAttribute("href")).toBe("/usage#limits");
    expect(closeButton()).toBeNull();
  },
);

test("closed, it comes back once at 95%, at the limit and the next day", async () => {
  await show(4.2, "2026-12-01");
  await close();
  expect(page.textContent).toBe("");
  expect(await show(4.7, "2026-12-01")).toBe("");

  expect(await show(4.75, "2026-12-01")).toContain("You've used 95%");
  await close();
  expect(await show(4.9, "2026-12-01")).toBe("");

  expect(await show(5, "2026-12-01")).toContain("You've reached");
  expect(await show(4.2, "2026-12-02")).toContain("You've used 84%");
});

test("closed, it comes back when the limit is changed the same day", async () => {
  await show(4.2, "2026-12-03");
  await close();
  expect(page.textContent).toBe("");

  queryClient.setQueryData(preferencesQueryOptions.queryKey, {
    ...preferences,
    dailyLimit: 10,
  });
  expect(await show(8.4, "2026-12-03")).toContain(
    "You've used 84% of today's $10.00 limit",
  );
});

test("a higher limit takes it away", async () => {
  await show(5);

  await act(async () => {
    queryClient.setQueryData(preferencesQueryOptions.queryKey, {
      ...preferences,
      dailyLimit: 10,
    });
    await new Promise((resolve) => setTimeout(resolve));
  });

  expect(page.textContent).toBe("");
});

test("without usage there is no banner", async () => {
  vi.mocked(fetch).mockResolvedValue(new Response("{}", { status: 502 }));

  await render();

  await vi.waitFor(() =>
    expect(queryClient.getQueryState(usageQueryOptions.queryKey)?.status).toBe(
      "error",
    ),
  );
  expect(page.textContent).toBe("");
});
