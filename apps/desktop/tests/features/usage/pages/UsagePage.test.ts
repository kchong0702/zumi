// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { fetch } from "@tauri-apps/plugin-http";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import UsagePage from "@/features/usage/pages/UsagePage";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";
import type { RunCost, UsageSummary } from "@/shared/api/usage";
import "@/i18n";
import { preferences } from "../../../shared/preferences";
import { usageOf } from "../../../shared/usage";

vi.mock("@tauri-apps/plugin-http", () => ({ fetch: vi.fn() }));

const run: RunCost = {
  runId: "run-1",
  threadId: "thread-1",
  kind: "general",
  question: "Plan my day",
  finishedAt: "2026-12-26T08:00:00Z",
  tokens: 310_000,
  cost: 0.19,
};

const used: UsageSummary = {
  ...usageOf(1.2),
  models: [
    { agent: "sothoth", model: "gpt-6-luna", tokens: 9_000_000, cost: 24 },
    { agent: "researcher", model: "gpt-6-luna", tokens: 600_000, cost: 0.6 },
    { agent: "zumi", model: "glm-5.3", tokens: 3_600_000, cost: 0 },
    { agent: "memory", model: "gpt-6-luna", tokens: 400_000, cost: 0.05 },
  ],
  tools: [
    { tool: "web_search", provider: "exa", calls: 96, failures: 1, cost: 0.48 },
    {
      tool: "browser_navigate",
      provider: null,
      calls: 1240,
      failures: 38,
      cost: null,
    },
  ],
  topRuns: [
    run,
    { ...run, runId: "run-2", kind: "research", question: "Kamal or Argo CD?" },
    { ...run, runId: "run-3", kind: "background", question: null, cost: 0 },
  ],
};

let page: HTMLElement;
let root: Root;
let load: () => Promise<Response>;
let save: (body: string) => Promise<Response>;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  queryClient.setQueryData(sessionQueryOptions.queryKey, {
    accessToken: "token",
    expiresAt: Date.now() + 300_000,
  });
  load = async () => Response.json(used);
  save = async (body) => Response.json({ ...preferences, ...JSON.parse(body) });
  vi.mocked(fetch).mockImplementation(async (url, init) => {
    if (String(url).endsWith("/api/usage")) return load();
    return init?.method === "PUT"
      ? save(String(init.body))
      : Response.json(preferences);
  });
  page = document.createElement("div");
  document.body.append(page);
  root = createRoot(page);
});

afterEach(() => {
  act(() => root.unmount());
  page.remove();
  queryClient.clear();
  vi.mocked(fetch).mockReset();
  vi.unstubAllGlobals();
});

const settle = () =>
  act(async () => {
    await vi.waitFor(() =>
      expect(queryClient.isFetching() + queryClient.isMutating()).toBe(0),
    );
    await new Promise((resolve) => setTimeout(resolve));
  });

const show = async (path = "/usage") => {
  await act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(
          MemoryRouter,
          { initialEntries: [path] },
          createElement(UsagePage),
        ),
      ),
    ),
  );
  await settle();
};

const rows = () =>
  [...page.querySelectorAll("tbody tr")].map((row) =>
    [...row.children].map(({ textContent }) => textContent),
  );

const input = (name: string) => {
  const label = [...page.querySelectorAll("label")].find(
    ({ textContent }) => textContent === name,
  );
  const control = label?.control;
  if (!(control instanceof HTMLInputElement)) throw new Error(`No ${name}`);
  return control;
};

const type = (name: string, value: string) =>
  act(async () => {
    Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      "value",
    )?.set?.call(input(name), value);
    input(name).dispatchEvent(new Event("input", { bubbles: true }));
  });

const button = (name: string) =>
  [...page.querySelectorAll("button")].find(
    ({ textContent }) => textContent === name,
  );

const press = async (name: string) => {
  await act(async () => button(name)?.click());
  await settle();
};

const saves = () =>
  vi
    .mocked(fetch)
    .mock.calls.filter(([, init]) => init?.method === "PUT")
    .map(([, init]) => JSON.parse(String(init?.body)));

test("it shows what was spent today, in 7 and 30 days, and the tokens of each agent", async () => {
  await show();

  expect(page.textContent).toMatch(/Today\$1\.20 of \$5\.00 limitResets at/);
  expect(page.textContent).toContain("Last 7 days$1.205 runs");
  expect(page.textContent).toContain(
    "13.6M9.6M Research agent · 3.6M Zumi · 400K Memory",
  );
});

test("every amount is in the currency the API gives", async () => {
  load = async () => Response.json({ ...used, currency: "EUR" });

  await show();

  expect(page.textContent).toContain("€1.20 of €5.00 limit");
  expect(page.textContent).toContain("Cost per run€Default €1.00");
  expect(page.textContent).not.toContain("$");
});

test("the research agent's helpers count as it, and a cost without a price shows a dash", async () => {
  await show();

  expect(rows()).toEqual([
    ["Research agent", "gpt-6-luna", "9.6M", "$24.60"],
    ["Memory", "gpt-6-luna", "400K", "$0.05"],
    ["Zumi", "glm-5.3", "3.6M", "—"],
    ["Web search · Exa", "96", "1", "$0.48"],
    ["Browser navigate", "1,240", "38", "—"],
  ]);
  expect(page.textContent).not.toMatch(/sothoth|researcher/i);
});

test("each day of the chart says what it cost, and the arrow keys go through them", async () => {
  await show();
  const days = page.querySelectorAll<HTMLElement>("ol li");
  expect(days).toHaveLength(30);
  expect(days[0]?.textContent).toBe("Nov 27 · $0.00 · 0 runs");
  expect(days[29]?.textContent).toBe("Today · $1.20 · 5 runs");

  days[29]?.focus();
  days[29]?.dispatchEvent(
    new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }),
  );

  expect(document.activeElement).toBe(days[28]);
});

test("an expensive run opens the chat when it was asked there", async () => {
  await show();

  expect(
    [...page.querySelectorAll('a[href="/chat"]')].map(
      ({ textContent }) => textContent,
    ),
  ).toEqual([
    "Plan my dayChat · 310K tokens · Dec 26$0.19",
    "Kamal or Argo CD?Deep research · 310K tokens · Dec 26$0.19",
  ]);
  expect(page.textContent).toContain("Note update · 310K tokens · Dec 26—");
});

test("limits are saved together and the page follows them", async () => {
  await show();
  expect(button("Save")?.disabled).toBe(true);

  await type("Daily spend", "10");
  await press("Save");

  expect(saves()).toEqual([{ runLimit: 1, dailyLimit: 10 }]);
  expect(page.textContent).toContain("$1.20 of $10.00 limit");
  expect(page.textContent).toContain("Saved");
  expect(button("Save")?.disabled).toBe(true);
});

test("reset fills in the defaults, which Save then saves", async () => {
  await show();
  await type("Cost per run", "3");
  await type("Daily spend", "20");
  await press("Save");

  await press("Reset to defaults");
  expect([input("Cost per run").value, input("Daily spend").value]).toEqual([
    "1.00",
    "5.00",
  ]);
  expect(saves()).toHaveLength(1);

  await press("Save");
  expect(saves().at(-1)).toEqual({ runLimit: 1, dailyLimit: 5 });
});

test.each(["", "0", "-1"])(
  "a daily limit of “%s” isn't saved",
  async (value) => {
    await show();

    await type("Daily spend", value);
    await press("Save");

    expect(saves()).toEqual([]);
  },
);

test("limits that can't be saved say so and stay as typed", async () => {
  save = async () => new Response("{}", { status: 502 });
  await show();

  await type("Daily spend", "10");
  await press("Save");

  expect(page.querySelector('[role="alert"]')?.textContent).toBe(
    "Your limits couldn't be saved. Try again.",
  );
  expect(input("Daily spend").value).toBe("10");
  expect(page.textContent).toContain("of $5.00 limit");
});

test("Raise limit lands on the daily limit", async () => {
  await show("/usage#limits");

  expect(document.activeElement).toBe(input("Daily spend"));
});

test("with nothing spent it says so and the limits can still be changed", async () => {
  load = async () => Response.json(usageOf(0, "2026-12-26", 0));

  await show();

  expect(page.textContent).toContain("Zumi hasn't spent anything");
  expect(page.querySelector("table")).toBeNull();
  expect(input("Daily spend").value).toBe("5.00");
});

test("usage that can't be loaded can be tried again", async () => {
  load = async () => new Response("{}", { status: 502 });
  await show();
  expect(page.textContent).toContain("Your usage couldn't be loaded.");

  load = async () => Response.json(used);
  await press("Try again");

  expect(page.textContent).not.toContain("couldn't be loaded");
  expect(page.textContent).toContain("$1.20 of $5.00 limit");
});

test("when usage can't be loaded the limits can still be changed", async () => {
  load = async () => new Response("{}", { status: 502 });
  await show();

  expect(page.textContent).toContain("Your usage couldn't be loaded.");
  expect(page.textContent).toContain("everything waits until it resets");
  expect(button("Reset to defaults")).toBeUndefined();
  await type("Daily spend", "10");
  await press("Save");
  expect(saves()).toEqual([{ runLimit: 1, dailyLimit: 10 }]);

  await type("Daily spend", "12");
  load = async () => Response.json(used);
  await press("Try again");

  expect(input("Daily spend").value).toBe("12");
  expect(page.textContent).toContain("Default $5.00");
  expect(button("Reset to defaults")).toBeDefined();
});
