import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import ZumiAnswer from "@/features/chat/components/ZumiAnswer";
import "@/i18n";

test("an answer shows a result's number without the run it came from", () => {
  const html = renderToStaticMarkup(
    createElement(
      ZumiAnswer,
      null,
      "The share was 0.12 [run_2:smallest_share] of all [requests].",
    ),
  );
  expect(html).toContain("The share was 0.12 of all [requests].");
});

test("an answer keeps code and a result with no number", () => {
  const html = renderToStaticMarkup(
    createElement(
      ZumiAnswer,
      null,
      "`data[run_1:run_2]` and the share = [run_2:smallest_share].",
    ),
  );
  expect(html).toContain("data[run_1:run_2]");
  expect(html).toContain("the share = [run_2:smallest_share].");
});

test("an answer calls an attached file by its name, or your file", () => {
  const asset = `asset:${"a".repeat(64)}`;
  const html = renderToStaticMarkup(
    createElement(
      ZumiAnswer,
      null,
      `[slides.pdf](${asset}) says so.\n\n- src_1: untitled, ${asset}, read today\n- src_2: Lecture 5, ${asset}, read today`,
    ),
  );
  expect(html).toContain("slides.pdf says so.");
  expect(html).toContain("src_1: your file, read today");
  expect(html).toContain("src_2: Lecture 5, your file, read today");
});
