import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import ZumiAnswer from "@/features/chat/components/ZumiAnswer";

test("an answer shows a result's number without the run it came from", () => {
  const html = renderToStaticMarkup(
    ZumiAnswer({
      children: "The share was 0.12 [run_2:smallest_share] of all [requests].",
    }),
  );
  expect(html).toContain("The share was 0.12 of all [requests].");
});

test("an answer keeps code and a result with no number", () => {
  const html = renderToStaticMarkup(
    ZumiAnswer({
      children: "`data[run_1:run_2]` and the share = [run_2:smallest_share].",
    }),
  );
  expect(html).toContain("data[run_1:run_2]");
  expect(html).toContain("the share = [run_2:smallest_share].");
});
