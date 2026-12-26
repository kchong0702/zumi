import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test } from "vitest";
import {
  itemsQueryOptions,
  type MarketplaceItem,
} from "@/features/marketplace";
import CapabilityCards from "@/features/navigation/components/CapabilityCards";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";
import { preferences } from "../../../shared/preferences";
import { server, skill } from "../../marketplace/items";

const show = (items: MarketplaceItem[], ...capabilitiesOff: string[]) => {
  queryClient.setQueryData(itemsQueryOptions.queryKey, items);
  queryClient.setQueryData(preferencesQueryOptions.queryKey, {
    ...preferences,
    capabilitiesOff,
  });
  const html = renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(MemoryRouter, null, createElement(CapabilityCards)),
    ),
  );
  return html.replaceAll(/<svg.*?<\/svg>/g, "").replaceAll(/(<[^>]*>)+/g, "|");
};

const active = (item: MarketplaceItem, name: string): MarketplaceItem => ({
  ...item,
  id: name,
  name,
  status: "active",
});

afterEach(() => queryClient.clear());

test("the first four that are on show with their kind, Core first", () => {
  const cards = show([
    active(skill, "One"),
    active(skill, "Two"),
    active(server, "Three"),
    active(server, "Four"),
  ]);

  expect(cards).toMatch(
    /Research\|Core\|.*One\|Skill\|.*Two\|Skill\|.*Three\|MCP\|/,
  );
  expect(cards).not.toContain("Four");
});

test("what is off or not installed leaves its place to the next", () => {
  const cards = show(
    [active(skill, "One"), skill, active(server, "Three")],
    "research",
    "One",
  );

  expect(cards).toContain("Three|MCP");
  expect(cards).not.toMatch(/Research|One|Weekly review/);
});

test("with everything off it says so and still opens the dialog", () => {
  const cards = show([], "research");

  expect(cards).toContain("All capabilities");
  expect(cards).toContain("Nothing is switched on.");
});
