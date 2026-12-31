import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test } from "vitest";
import type { Schedule } from "@/features/schedule/api/schedules";
import SchedulePage from "@/features/schedule/pages/SchedulePage";
import { schedulesQueryOptions } from "@/features/schedule/queries/schedules";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";

const job: Schedule = {
  id: "job-1",
  task: "Send me a morning brief",
  when: { repeats: "weekly", days: ["monday"], time: "08:00" },
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  status: "on",
  nextRunAt: "2027-01-04T08:00:00Z",
  lastRun: null,
  version: 1,
};

const show = (jobs?: Schedule[]) => {
  if (jobs) queryClient.setQueryData(schedulesQueryOptions.queryKey, jobs);
  return renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(MemoryRouter, null, createElement(SchedulePage)),
    ),
  );
};

afterEach(() => queryClient.clear());

test("without jobs the page says to ask Zumi in chat and links there", () => {
  const html = show([]);

  expect(html).toContain("Ask Zumi in chat");
  expect(html).toContain("Send me a morning brief every weekday at 8");
  expect(html).toContain('href="/chat"');
  expect(html).not.toContain('role="switch"');
});

test("a job shows what it does, when, its next run and a switch that is on", () => {
  const html = show([job]);

  expect(html).toContain("Send me a morning brief");
  expect(html).toContain("Every Monday at");
  expect(html).toContain("Next run");
  expect(html).toContain('aria-checked="true"');
  expect(html).not.toMatch(/Runs once|Last run|Paused/);
});

test("a one-off runs once, a paused job is off, and a finished one has no switch", () => {
  const once: Schedule = {
    ...job,
    when: { repeats: "once", date: "2027-01-05", time: "08:00" },
  };

  expect(show([once])).toContain("Runs once, then stops");
  expect(show([{ ...once, status: "paused", nextRunAt: null }])).toMatch(
    /Paused.*aria-checked="false"/,
  );
  const done = show([{ ...once, status: "done", nextRunAt: null }]);
  expect(done).toContain("Done");
  expect(done).not.toMatch(/role="switch"|Next run|Runs once/);
  const missed = show([{ ...once, status: "missed", nextRunAt: null }]);
  expect(missed).toContain("Didn&#x27;t run");
  expect(missed).not.toMatch(/role="switch"|Done/);
});

test.each([
  ["worked", "worked"],
  ["failed", "something went wrong"],
  ["sign_in_needed", "you need to sign in again"],
  ["unavailable", "it couldn&#x27;t start"],
] as const)("a last run that ended as %s says %s", (result, words) => {
  const html = show([
    { ...job, lastRun: { at: "2026-12-21T08:00:00Z", result } },
  ]);

  expect(html).toMatch(new RegExp(`Last run .*${words}`));
  expect(html).toContain("Next run");
});
