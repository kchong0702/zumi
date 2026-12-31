import { QueryClientProvider } from "@tanstack/react-query";
import { mockIPC } from "@tauri-apps/api/mocks";
import { fetch } from "@tauri-apps/plugin-http";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { MarketplaceItem } from "@/features/marketplace/api/marketplace";
import ItemCard from "@/features/marketplace/components/ItemCard";
import {
  approveItemMutationOptions,
  itemsQueryOptions,
  removeItemMutationOptions,
} from "@/features/marketplace/queries/marketplace";
import { useConnectionStore } from "@/features/marketplace/state/connectionStore";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";
import { preferences } from "../../../shared/preferences";
import { server, skill } from "../items";

vi.mock("@tauri-apps/plugin-http");

const request = {
  redirectUri: "http://127.0.0.1:4000",
  codeChallenge: "challenge",
  state: "state-1",
};
const authorization = {
  code: "abc",
  codeVerifier: "verifier",
  redirectUri: request.redirectUri,
};
const consent = { url: "https://accounts.acme.test/consent" };

const browser = vi.fn<(page: unknown) => Promise<unknown>>();
const commands: string[] = [];

const answer = (status: number, body: unknown) =>
  vi
    .mocked(fetch)
    .mockResolvedValueOnce(new Response(JSON.stringify(body), { status }));

const sent = () =>
  vi
    .mocked(fetch)
    .mock.calls.map(([url, init]) => [
      init?.method,
      String(url).replace(/^.*\/api/, "/api"),
      init?.body && JSON.parse(String(init.body)),
    ]);

const approve = (item: MarketplaceItem) =>
  queryClient
    .getMutationCache()
    .build(queryClient, approveItemMutationOptions(item.id))
    .execute(item)
    .catch(() => undefined);

const card = (item: MarketplaceItem) =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(ItemCard, { item }),
    ),
  ).replaceAll("&#x27;", "'");

beforeEach(() => {
  vi.stubGlobal("window", globalThis);
  mockIPC((command, page) => {
    if (command === "access_token")
      return { accessToken: "app-token", expiresIn: 300 };
    commands.push(command);
    if (command === "start_connection") return request;
    if (command === "finish_connection") return browser(page);
  });
  browser.mockResolvedValue(authorization);
  queryClient.setQueryData(itemsQueryOptions.queryKey, []);
});

afterEach(() => {
  commands.length = 0;
  queryClient.clear();
  vi.mocked(fetch).mockReset();
  browser.mockReset();
  vi.unstubAllGlobals();
});

test("installing a skill sends the version the user approved and opens no browser", async () => {
  answer(200, skill);

  await approve(skill);

  expect(sent()).toEqual([
    ["PUT", "/api/marketplace/weekly-review", { version: "1.1" }],
  ]);
  expect(commands).toEqual([]);
  expect(
    queryClient.getQueryState(itemsQueryOptions.queryKey)?.isInvalidated,
  ).toBe(true);
});

test.each(["available", "reconnect_needed"] as const)(
  "connecting a server that is %s goes through the provider's page",
  async (status) => {
    answer(200, consent);
    answer(200, server);

    await approve({ ...server, status });

    expect(sent()).toEqual([
      ["POST", "/api/marketplace/acme-mail/authorization", request],
      ["PUT", "/api/marketplace/acme-mail", { version: "1.0", authorization }],
    ]);
    expect(browser).toHaveBeenCalledWith({ state: "state-1", ...consent });
  },
);

test("updating a connected server keeps its account", async () => {
  answer(200, server);

  await approve({ ...server, status: "update_available" });

  expect(sent()).toEqual([
    ["PUT", "/api/marketplace/acme-mail", { version: "1.0" }],
  ]);
  expect(commands).toEqual([]);
});

test("only while the browser is open is the item marked as waiting for it", async () => {
  const inBrowser = () => useConnectionStore.getState().inBrowser;
  browser.mockImplementation(async () => {
    expect(inBrowser()).toEqual(["acme-mail"]);
    expect(card(server)).not.toContain("Connect MCP");
    return authorization;
  });
  vi.mocked(fetch).mockImplementation(async () => {
    expect(inBrowser()).toEqual([]);
    return new Response(JSON.stringify(consent));
  });

  await approve(server);

  expect(sent()).toHaveLength(2);
  expect(inBrowser()).toEqual([]);
});

test.each([
  ["refused", "Acme gave Zumi no access, so Acme Mail isn't connected."],
  ["timed_out", "The browser took too long. Try again."],
  ["browser", "Your browser couldn't be opened."],
  ["not_https", "isn't secure, so Zumi didn't open it."],
  ["failed", "That didn't work. Try again."],
])(
  "a browser that ended as %s connects nothing and says why",
  async (code, words) => {
    browser.mockRejectedValue(code);
    answer(200, consent);

    await approve(server);

    expect(sent()).toHaveLength(1);
    expect(card(server)).toContain(words);
  },
);

test("cancelling connects nothing and shows no error", async () => {
  browser.mockRejectedValue("cancelled");
  answer(200, consent);

  await approve(server);

  expect(sent()).toHaveLength(1);
  expect(card(server)).not.toContain('role="alert"');
  expect(card(server)).toContain("Connect MCP");
});

test("a connection that another replaced leaves the other waiting for the browser", async () => {
  const { enterBrowser, leaveBrowser } = useConnectionStore.getState();
  enterBrowser("other");
  browser.mockRejectedValue("cancelled");
  answer(200, consent);

  await approve(server);

  expect(useConnectionStore.getState().inBrowser).toEqual(["other"]);
  leaveBrowser("other");
});

test("without a consent page the app stops only that connection", async () => {
  const cancelled = vi.fn<(connection: unknown) => void>();
  mockIPC((command, connection) => {
    if (command === "access_token")
      return { accessToken: "app-token", expiresIn: 300 };
    if (command === "start_connection") return request;
    if (command === "cancel_connection") cancelled(connection);
  });
  answer(502, { code: "provider_unavailable" });

  await approve(server);

  expect(cancelled).toHaveBeenCalledExactlyOnceWith({ state: "state-1" });
  expect(card(server)).toContain("Acme can't be reached right now.");
});

test.each([
  [409, "item_changed", "Acme Mail just changed."],
  [409, "built_in", "Acme Mail is built in"],
  [409, "not_set_up", "Acme Mail isn't set up on this Zumi yet."],
  [409, "other_account", "connected to Acme with a different account"],
  [422, "access_not_granted", "leave every permission ticked"],
  [422, "invalid_request", "That didn't work."],
  [502, "provider_unavailable", "Acme can't be reached right now."],
])("a %i %s says what to do", async (status, code, words) => {
  answer(200, consent);
  answer(status, { code });

  await approve(server);

  expect(card(server)).toContain(words);
});

const remove = (item: MarketplaceItem) =>
  queryClient
    .getMutationCache()
    .build(queryClient, removeItemMutationOptions(item.id))
    .execute()
    .catch(() => undefined);

test("removing an item asks nothing and reloads the list", async () => {
  answer(200, skill);
  answer(200, { ...preferences, capabilitiesOff: ["research"] });

  await remove(skill);
  await vi.waitFor(() => expect(queryClient.isMutating()).toBe(0));

  expect(sent()).toEqual([
    ["DELETE", "/api/marketplace/weekly-review", undefined],
    [undefined, "/api/preferences", undefined],
  ]);
  expect(
    queryClient.getQueryState(itemsQueryOptions.queryKey)?.isInvalidated,
  ).toBe(true);
});

test("an item that was off when it was removed is on when it is installed again", async () => {
  answer(200, skill);
  answer(200, { ...preferences, capabilitiesOff: ["research", skill.id] });
  answer(200, { ...preferences, capabilitiesOff: ["research"] });

  await remove(skill);
  await vi.waitFor(() => expect(queryClient.isMutating()).toBe(0));

  expect(sent().at(-1)).toEqual([
    "PUT",
    "/api/preferences",
    { capabilitiesOff: ["research"] },
  ]);
  expect(
    queryClient.getQueryData(preferencesQueryOptions.queryKey)?.capabilitiesOff,
  ).toEqual(["research"]);
});

test("an item that couldn't be removed stays off", async () => {
  answer(502, {});

  await remove(skill);

  expect(sent()).toHaveLength(1);
});
