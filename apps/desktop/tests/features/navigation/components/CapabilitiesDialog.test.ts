// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { fetch } from "@tauri-apps/plugin-http";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { MarketplaceItem } from "@/features/marketplace";
import CapabilitiesDialog from "@/features/navigation/components/CapabilitiesDialog";
import { useNavigationStore } from "@/features/navigation/state/navigationStore";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";
import "@/i18n";
import { preferences } from "../../../shared/preferences";
import { server, skill } from "../../marketplace/items";

vi.mock("@tauri-apps/plugin-http", () => ({ fetch: vi.fn() }));

const installed: MarketplaceItem[] = [
  { ...skill, status: "active" },
  { ...server, status: "reconnect_needed" },
];

let root: Root;
let items: () => Promise<Response>;
let load: () => Promise<Response>;
let save: (capabilitiesOff: string[]) => Promise<Response>;
let saved: string[][];
let stored: string[];

const answer = (capabilitiesOff: string[]) =>
  Response.json({ ...preferences, capabilitiesOff });

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  queryClient.setQueryData(sessionQueryOptions.queryKey, {
    accessToken: "token",
    expiresAt: Date.now() + 300_000,
  });
  saved = [];
  stored = [];
  items = async () => Response.json(installed);
  load = async () => answer(stored);
  save = async (off) => answer(off);
  vi.mocked(fetch).mockImplementation(async (url, init) => {
    if (String(url).endsWith("/api/marketplace")) return items();
    if (init?.method !== "PUT") return load();
    const { capabilitiesOff } = JSON.parse(String(init.body));
    saved.push(capabilitiesOff);
    const response = await save(capabilitiesOff);
    if (response.ok) stored = capabilitiesOff;
    return response;
  });
  root = createRoot(document.createElement("div"));
  useNavigationStore.getState().open("capabilities");
});

afterEach(() => {
  act(() => root.unmount());
  queryClient.clear();
  useNavigationStore.getState().close();
  vi.mocked(fetch).mockReset();
  vi.unstubAllGlobals();
});

const tick = () => new Promise((resolve) => setTimeout(resolve));

const settle = () =>
  act(async () => {
    await vi.waitFor(() =>
      expect(queryClient.isFetching() + queryClient.isMutating()).toBe(0),
    );
    await tick();
  });

const open = () =>
  act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(MemoryRouter, null, createElement(CapabilitiesDialog)),
      ),
    ),
  );

const show = async () => {
  await open();
  await settle();
};

const text = () => document.body.textContent;

const switches = () =>
  Object.fromEntries(
    [...document.querySelectorAll('[role="switch"]')].map((control) => [
      control.getAttribute("aria-label"),
      control.getAttribute("aria-checked") === "true",
    ]),
  );

const toggle = (name: string) =>
  act(async () => {
    document
      .querySelector<HTMLButtonElement>(`[role="switch"][aria-label="${name}"]`)
      ?.click();
    await tick();
  });

test("Research and what the user installed are listed, and nothing else", async () => {
  const other = (status: MarketplaceItem["status"]): MarketplaceItem => ({
    ...skill,
    id: status,
    name: status,
    status,
  });
  items = async () =>
    Response.json([
      ...installed,
      other("update_available"),
      other("built_in"),
      other("available"),
      other("not_set_up"),
    ]);

  await show();

  expect(switches()).toEqual({
    Research: true,
    "Weekly review": true,
    update_available: true,
    "Acme Mail": true,
  });
});

test("what is off says what Zumi no longer does", async () => {
  load = async () => answer(["research", skill.id]);

  await show();

  expect(switches()).toEqual({
    Research: false,
    "Weekly review": false,
    "Acme Mail": true,
  });
  expect(text()).toContain(
    "Zumi won't research, write new quizzes or start experiments. Your notes stay.",
  );
  expect(text()).toContain("Zumi won't use it. It stays installed.");
});

test("quick switches show at once and are saved one after another", async () => {
  const answers: (() => void)[] = [];
  save = (off) =>
    new Promise((resolve) => answers.push(() => resolve(answer(off))));
  await show();

  await toggle("Research");
  await toggle("Weekly review");
  await toggle("Acme Mail");
  await toggle("Research");

  const chosen = { Research: true, "Weekly review": false, "Acme Mail": false };
  expect(switches()).toEqual(chosen);
  expect(saved).toEqual([["research"]]);

  for (const count of [1, 2, 3, 4]) {
    await vi.waitFor(() => expect(answers).toHaveLength(count));
    await act(async () => {
      answers[count - 1]?.();
      await tick();
    });
    expect(switches()).toEqual(chosen);
  }
  expect(saved.at(-1)).toEqual([skill.id, server.id]);
});

test("a switch keeps what another device changed since the list was read", async () => {
  await show();
  stored = [server.id];

  await toggle("Weekly review");
  await settle();

  expect(saved).toEqual([[server.id, skill.id]]);
  expect(switches()).toEqual({
    Research: true,
    "Weekly review": false,
    "Acme Mail": false,
  });
});

test("a switch that can't be saved goes back alone and says so", async () => {
  save = async (off) =>
    off.includes("research")
      ? new Response("{}", { status: 500 })
      : answer(off);
  await show();

  await toggle("Research");
  await toggle("Weekly review");
  await settle();

  expect(switches()).toEqual({
    Research: true,
    "Weekly review": false,
    "Acme Mail": true,
  });
  expect(document.querySelectorAll('[role="alert"]')).toHaveLength(1);
  expect(text()).toContain("That wasn't saved, so it's back as it was.");
});

test("the tabs and the search narrow the list", async () => {
  await show();
  const tab = (name: string) =>
    act(async () =>
      [...document.querySelectorAll('[role="tab"]')]
        .find(({ textContent }) => textContent === name)
        ?.dispatchEvent(
          new MouseEvent("mousedown", { bubbles: true, button: 0 }),
        ),
    );
  const search = (query: string) =>
    act(async () => {
      const input = document.querySelector("input");
      Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype,
        "value",
      )?.set?.call(input, query);
      input?.dispatchEvent(new Event("input", { bubbles: true }));
    });

  await tab("MCP");
  expect(Object.keys(switches())).toEqual(["Acme Mail"]);
  await search("week");
  expect(text()).toContain("Nothing matches.");
  await tab("All");
  expect(Object.keys(switches())).toEqual(["Weekly review"]);
});

test("a tab with nothing installed points to the Marketplace", async () => {
  items = async () => Response.json([]);

  await show();
  expect(switches()).toEqual({ Research: true });
  expect(text()).not.toContain("Nothing here yet.");

  await act(async () =>
    [...document.querySelectorAll<HTMLElement>('[role="tab"]')]
      .find(({ textContent }) => textContent === "Skills")
      ?.dispatchEvent(
        new MouseEvent("mousedown", { bubbles: true, button: 0 }),
      ),
  );
  expect(text()).toContain("Nothing here yet. Add one from the Marketplace.");
  expect(document.querySelector('a[href="/marketplace"]')).not.toBeNull();
});

test("nothing can be switched before it is known what is off", async () => {
  let arrive: (response: Response) => void = () => {};
  load = () =>
    new Promise((resolve) => {
      arrive = resolve;
    });

  await open();
  expect(switches()).toEqual({});
  expect(text()).toContain("Loading…");

  await act(async () => arrive(answer(["research"])));
  await settle();
  expect(switches()).toMatchObject({ Research: false });
});

test("without the marketplace Research can still be switched, and the rest tried again", async () => {
  items = async () => new Response("{}", { status: 502 });
  await show();

  expect(switches()).toEqual({ Research: true });
  expect(text()).toContain("Your capabilities couldn't all be loaded.");

  items = async () => Response.json(installed);
  await act(async () =>
    document.querySelector<HTMLButtonElement>('[role="alert"] button')?.click(),
  );
  await settle();
  expect(Object.keys(switches())).toHaveLength(3);
  expect(text()).not.toContain("couldn't all be loaded");
});
