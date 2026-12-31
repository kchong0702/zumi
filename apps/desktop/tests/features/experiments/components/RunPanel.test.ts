import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import {
  type ExperimentRun,
  RunFailedError,
} from "@/features/experiments/api/experiments";
import RunPanel from "@/features/experiments/components/RunPanel";
import { HttpError } from "@/shared/api/http";
import "@/i18n";

const run: ExperimentRun = {
  run: "run_12",
  claim: "It holds.",
  verdict: "failed",
  result: {},
  startedBy: "user",
  startedAt: "2026-12-23T09:00:00Z",
  durationMs: 400,
  exitCode: 1,
  changedFiles: ["main.py"],
};

const show = ({
  changes = {},
  running = null,
  error = null,
}: {
  changes?: Partial<ExperimentRun>;
  running?: string | null;
  error?: Error | null;
}) =>
  renderToStaticMarkup(
    createElement(RunPanel, {
      experiment: {
        runs: [{ ...run, ...changes }],
        scriptPath: "main.py",
        output: "Traceback\n",
        edited: false,
        editedFiles: [],
      },
      running,
      error,
    }),
  );

test("a run shows what it has printed so far and that leaving stops it", () => {
  const html = show({ running: "counting\n" });

  expect(html).toContain("$ python main.py\ncounting");
  expect(html).toContain("Leaving this page stops it.");
  expect(html).not.toContain("Traceback");
});

test.each([
  [{ exitCode: 1 }, "Stopped with an error after 0.4 s · exit 1"],
  [{ exitCode: 0 }, "it gave no number to check the claim with"],
  [{ exitCode: -1 }, "This run didn&#x27;t finish."],
  [
    { exitCode: 0, verdict: "supported" as const },
    "Finished in 0.4 s · exit 0<",
  ],
])("a run that ended with %o says how", (changes, said) => {
  expect(show({ changes })).toContain(said);
});

test.each([
  [new RunFailedError("result_edited"), "so the note was left as it is"],
  [new RunFailedError("lost"), "The connection was lost"],
  [new HttpError(429), "Other experiments are still running"],
  [
    new HttpError(402, "daily_limit_reached"),
    "You&#x27;ve reached your daily limit. You can raise it in Usage",
  ],
  [new HttpError(502), "This couldn&#x27;t be run. Try again."],
])("a rerun that failed says why in plain words", (error, said) => {
  const html = show({ error });

  expect(html).toContain(said);
  expect(html).toContain("Traceback");
});
