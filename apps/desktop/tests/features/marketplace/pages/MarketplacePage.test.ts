import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, expect, test } from "vitest";
import type { MarketplaceItem } from "@/features/marketplace/api/marketplace";
import MarketplacePage from "@/features/marketplace/pages/MarketplacePage";
import { alwaysAllowedQueryOptions } from "@/features/marketplace/queries/alwaysAllowed";
import { itemsQueryOptions } from "@/features/marketplace/queries/marketplace";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";
import { server, skill } from "../items";

const show = (items?: MarketplaceItem[]) => {
  if (items) queryClient.setQueryData(itemsQueryOptions.queryKey, items);
  return renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(MarketplacePage),
    ),
  );
};

const buttonsOf = (item: MarketplaceItem) =>
  [
    ...show([item]).matchAll(
      /<button type="button" class="[^"]*">(.*?)<\/button>/g,
    ),
  ].map(([, label]) => label?.replace(/<svg.*<\/svg>/, ""));

afterEach(() => queryClient.clear());

test("the page says that it is loading until the items arrive", () => {
  expect(show()).toContain("Loading…");
});

test("the tabs count the skills and the MCP servers", () => {
  const html = show([skill, { ...skill, id: "other" }, server]);

  expect(html).toContain("Skills (2)");
  expect(html).toContain("MCP servers (1)");
});

test("a skill shows where it is from and its instruction", () => {
  const html = show([skill]);

  expect(html).toContain("Productivity · v1.1 · Zumi");
  expect(html).toContain("List what got done.");
  expect(html).not.toContain("Tools:");
});

test("an MCP server shows its address, its tools and the connected account", () => {
  const html = show([
    { ...server, status: "active", account: "me@example.com" },
  ]);

  expect(html).toContain("HTTP · Acme · 2 tools");
  expect(html).toContain("https://mcp.acme.test/mail");
  expect(html).toContain("Tools: search_threads · create_draft");
  expect(html).toContain("me@example.com");
  expect(html).toContain("Connected");
});

test.each<[MarketplaceItem["status"], string[], string[]]>([
  ["built_in", [], []],
  ["available", ["Install skill"], ["Connect MCP"]],
  ["active", ["Uninstall"], ["Disconnect"]],
  ["update_available", ["Uninstall", "Update"], ["Disconnect", "Update"]],
  ["reconnect_needed", ["Reconnect", "Uninstall"], ["Reconnect", "Disconnect"]],
  ["not_set_up", [], []],
])(
  "an item that is %s offers only what it allows",
  (status, ofSkill, ofServer) => {
    expect(buttonsOf({ ...skill, status })).toEqual(ofSkill);
    expect(buttonsOf({ ...server, status })).toEqual(ofServer);
  },
);

test("what an item without a button is gets said", () => {
  expect(show([{ ...skill, status: "built_in" }])).toContain("Built in");
  expect(show([{ ...server, status: "not_set_up" }])).toContain(
    "This isn't set up on this Zumi yet.".replace("'", "&#x27;"),
  );
});

test("what Zumi does without asking is listed only when there is something", () => {
  const title = "Zumi does these without asking";
  expect(show([skill])).not.toContain(title);

  queryClient.setQueryData(alwaysAllowedQueryOptions.queryKey, [
    "gmail_send_message",
    "notion_add_page",
  ]);
  const html = show([skill]);

  expect(html).toContain(title);
  expect(html).toContain("Send emails");
  expect(html).toContain("notion add page");
  expect(html.match(/Ask me again/g)).toHaveLength(2);
});
