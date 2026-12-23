import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { MarketplaceItem } from "@/features/marketplace/api/marketplace";
import Approval from "@/features/marketplace/components/Approval";
import "@/i18n";
import { server, skill } from "../items";

const show = (item: MarketplaceItem) =>
  renderToStaticMarkup(
    createElement(Approval, {
      item,
      onCancel: () => undefined,
      onApprove: () => undefined,
    }),
  );

test("an approval lists everything the item can do", () => {
  const html = show(skill);

  expect(html).toContain("Here is everything it can do.");
  expect(html).toContain("<dt>Reads</dt><dd>Your calendar</dd>");
  expect(html).toContain("<dt>Runs</dt><dd>Instructions only, no code</dd>");
});

test("an approval asks about what is about to happen", () => {
  expect(show(skill)).toContain("Install Weekly review?");
  expect(show(server)).toContain("Connect Acme Mail?");
  expect(show({ ...server, status: "reconnect_needed" })).toContain(
    "Connect Acme Mail?",
  );
  expect(show({ ...server, status: "update_available" })).toContain(
    "Update Acme Mail?",
  );
});
