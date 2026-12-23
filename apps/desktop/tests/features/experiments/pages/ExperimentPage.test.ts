import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, expect, test } from "vitest";
import type {
  ExperimentDetails,
  ExperimentFile,
} from "@/features/experiments/api/experiments";
import ExperimentPage from "@/features/experiments/pages/ExperimentPage";
import {
  experimentQueryOptions,
  filesQueryOptions,
} from "@/features/experiments/queries/experiments";
import {
  type Draft,
  draftsKey,
  useDraftStore,
} from "@/features/experiments/state/draftStore";
import { notesQueryOptions } from "@/shared/api/notes";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions, toSession } from "@/shared/api/session";
import "@/i18n";

const name = "modulo-hits";

const experiment: ExperimentDetails = {
  runs: [
    {
      run: "run_12",
      claim: "Nine in ten numbers aren't multiples of ten.",
      verdict: "supported",
      result: { hit_rate: "0.9" },
      startedBy: "agent",
      startedAt: "2026-12-23T09:00:00Z",
      durationMs: 1840,
      exitCode: 0,
      changedFiles: [],
    },
  ],
  scriptPath: "main.py",
  output: "scored 180\n",
  edited: false,
  editedFiles: [],
};

const files: ExperimentFile[] = [
  { path: "main.py", sha: "sha-1", content: "print(1)\n" },
  { path: "native/softmax.cu", sha: "sha-2", content: "__global__\n" },
];

const noteOf = (title: string) => ({
  path: `K8s/${title}.md`,
  subject: "K8s",
  title,
  updatedAt: "2026-12-23T09:00:00Z",
  sourceCount: 0,
  experiments: [{ name, run: "run_12" }],
});

const show = (
  changes: Partial<ExperimentDetails> = {},
  code: ExperimentFile[] = files,
) => {
  queryClient.setQueryData(
    sessionQueryOptions.queryKey,
    toSession({
      accessToken: `.${btoa(JSON.stringify({ sub: "ada" }))}.`,
      expiresIn: 300,
    }),
  );
  queryClient.setQueryData(experimentQueryOptions(name).queryKey, {
    ...experiment,
    ...changes,
  });
  queryClient.setQueryData(filesQueryOptions(name).queryKey, code);
  return render();
};

const render = () =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(
        MemoryRouter,
        { initialEntries: [`/experiments/${name}`] },
        createElement(
          Routes,
          null,
          createElement(Route, {
            path: "/experiments/:name",
            element: createElement(ExperimentPage),
          }),
        ),
      ),
    ),
  );

const runButton = (html: string) =>
  /<button[^>]*>(?:(?!<\/button>).)*Run<\/button>/.exec(html)?.[0];

const keep = (draft: Draft, userId = "ada") =>
  Object.assign(useDraftStore.getInitialState(), {
    experiments: { [draftsKey(userId, name)]: { "main.py": draft } },
  });

afterEach(() => {
  queryClient.clear();
  Object.assign(useDraftStore.getInitialState(), { experiments: {} });
});

test("the page says that it is loading", () => {
  expect(render()).toContain("Loading…");
});

test("the page shows the claim, the files, the last output and the runs", () => {
  const html = show();

  expect(html).toContain("Experiment · supported · run 1");
  expect(html).toContain("Claim: Nine in ten numbers");
  expect(html).toContain("experiments/modulo-hits · saved in your notes");
  expect(html).toContain("softmax.cu");
  expect(html).toContain("$ python main.py\nscored 180");
  expect(html).toContain("Finished in 1.8 s · exit 0");
  expect(html).toContain("History · 1");
  expect(html).toContain("Add to note");
  expect(html).not.toContain("Edited by you");
  expect(runButton(html)).not.toContain("disabled");
});

test("edited code says to run it again, and what its note says until then", () => {
  const edited = { edited: true, editedFiles: ["main.py"] };

  expect(show(edited)).toContain("Run it to check the claim again.</p>");
  expect(show(edited)).toContain('aria-label="Edited by you"');

  queryClient.setQueryData(notesQueryOptions.queryKey, [noteOf("Pods")]);
  expect(show(edited)).toContain("Until then the note says");
});

test("an experiment in two notes names both, each with its own Undo", () => {
  queryClient.setQueryData(notesQueryOptions.queryKey, [
    noteOf("Pods"),
    noteOf("Services"),
  ]);
  const html = show();

  expect(html).toContain("K8s / Pods</a>");
  expect(html).toContain("K8s / Services</a>");
  expect(html.match(/>Undo</g)).toHaveLength(2);
  expect(html).not.toContain("Add to note");
});

test("a rerun keeps the mark on the files the user changed", () => {
  const html = show({ editedFiles: ["main.py"] });

  expect(html).toContain('aria-label="Edited by you"');
  expect(html).not.toContain("Run it to check the claim again.");
});

test("text that isn't saved yet says so", () => {
  keep({ text: "print(2)\n", sha: "sha-1" });

  expect(show()).toContain("experiments/modulo-hits · saving…");
});

test("a failed save says the text is kept and can be tried again", () => {
  keep({ text: "print(2)\n", sha: "sha-1", problem: "failed" });
  const html = show();

  expect(html).toContain("experiments/modulo-hits · not saved");
  expect(html).toContain("couldn&#x27;t be saved. Your changes are kept");
  expect(html).toContain("Try again");
});

test("a file changed elsewhere asks which version to keep before it runs", () => {
  keep({ text: "print(2)\n", sha: "sha-0", problem: "changed" });
  const html = show();

  expect(html).toContain("Keep my version");
  expect(html).toContain("Use the other version");
  expect(runButton(html)).toContain("disabled");
});

test("a file deleted elsewhere keeps the user's text until they discard it", () => {
  keep({ text: "print(2)\n", sha: "sha-0", problem: "deleted" });
  const html = show({}, files.slice(1));

  expect(html).toContain("was deleted somewhere else");
  expect(html).toContain("Discard my version");
  expect(html).toContain("main.py</span>");
  expect(runButton(html)).toContain("disabled");
});

test("text another user typed on this device doesn't show", () => {
  keep({ text: "print(2)\n", sha: "sha-1" }, "grace");

  expect(show()).toContain("experiments/modulo-hits · saved in your notes");
});

test("code that isn't Python can be edited but not run", () => {
  const html = show({ scriptPath: "native/softmax.cu" });

  expect(html).toContain("Zumi can only run Python here");
  expect(html).toContain("CUDA · can be edited but not run here");
  expect(runButton(html)).toContain("disabled");
});

test("a missing script says there is nothing to run", () => {
  const html = show({}, files.slice(1));

  expect(html).toContain("“main.py” is missing");
  expect(runButton(html)).toContain("disabled");
});
