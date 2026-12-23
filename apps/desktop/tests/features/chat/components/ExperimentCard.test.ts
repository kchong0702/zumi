import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test } from "vitest";
import type { Experiment } from "@/features/chat/api/experiments";
import ExperimentCard from "@/features/chat/components/ExperimentCard";
import { notesQueryOptions } from "@/shared/api/notes";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";

const experiment: Experiment = {
  runId: "run-1",
  name: "modulo-hits",
  claim: "Nine in ten numbers aren't multiples of ten.",
  prediction: { metric: "hit_rate", operator: ">=", threshold: "0.8" },
  run: "run_12",
  verdict: "supported",
  result: { hit_rate: "0.9", trials: "1000" },
  durationMs: 1840,
  codePath: "experiments/modulo-hits",
};

const show = (changes: Partial<Experiment> = {}) =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(
        MemoryRouter,
        null,
        createElement(ExperimentCard, {
          experiment: { ...experiment, ...changes },
        }),
      ),
    ),
  );

afterEach(() => queryClient.clear());

test("a supported result shows its numbers, what the claim needed and Add to note", () => {
  const html = show();

  expect(html).toContain("Experiment · supported");
  expect(html).toContain('<th scope="row">hit rate</th><td>0.9</td>');
  expect(html).toContain('<th scope="row">trials</th><td>1000</td>');
  expect(html).toContain(
    "The claim needed “hit rate” to be at least 0.8. It came out at 0.9, so the result supports the claim.",
  );
  expect(html).toContain("Research agent · Python · 1.8 s");
  expect(html).toContain(
    "Code saved in experiments/modulo-hits · not in a note yet",
  );
  expect(html).toContain("Add to note");
  expect(html).toMatch(/href="\/experiments\/modulo-hits"[^>]*>Open code</);
});

test("a result that misses the claim says so and can go in a note too", () => {
  const html = show({ verdict: "refuted", result: { hit_rate: "0.5" } });

  expect(html).toContain("Experiment · not supported");
  expect(html).toContain("so the result doesn&#x27;t support the claim.");
  expect(html).toContain("Add to note");
});

const filed = (run: string) =>
  queryClient.setQueryData(notesQueryOptions.queryKey, [
    {
      path: "K8s/Pods.md",
      subject: "K8s",
      title: "Pods",
      updatedAt: "2026-12-23T09:00:00Z",
      sourceCount: 0,
      experiments: [{ name: "modulo-hits", run }],
    },
  ]);

test("a result in a note links to it and offers Undo", () => {
  filed("run_12");
  const html = show();

  expect(html).toContain('<a href="/notes/K8s/Pods.md"');
  expect(html).toContain("K8s / Pods</a>");
  expect(html).toContain("Undo");
  expect(html).not.toContain("Add to note");
  expect(html).not.toContain("not in a note yet");
});

test("a result whose note shows a newer one can be added again", () => {
  filed("run_13");
  const html = show();

  expect(html).toContain("Add to note");
  expect(html).not.toContain("Undo");
});

test("nothing can go in a note while the experiment or its reply goes on", () => {
  const running = { run: null, verdict: null, result: {}, durationMs: null };

  expect(show({ ...running, codePath: null })).toContain(
    "Experiment · running",
  );
  expect(show({ ...running, codePath: null })).not.toContain("Add to note");
  expect(show({ codePath: null })).not.toContain("Add to note");
  expect(show({ codePath: null })).not.toContain("Open code");
});

test("a failed experiment leaves the claim untested and offers no note", () => {
  const html = show({ verdict: "failed", result: {} });

  expect(html).toContain("Experiment · failed");
  expect(html).toContain("so the claim is still untested.");
  expect(html).not.toContain("Add to note");
});

test("a claim from the web shows as plain text", () => {
  expect(show({ claim: "<img src=x onerror=alert(1)>" })).not.toContain("<img");
});
