import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import RunReply from "@/features/chat/components/RunReply";
import ZumiAnswer from "@/features/chat/components/ZumiAnswer";
import type { ContentPart } from "@/features/chat/lib/attachments";
import "@/i18n";

test("an action that still waits for the user isn't shown as a finished step", () => {
  const html = renderToStaticMarkup(
    createElement(RunReply, {
      run: {
        id: "run-1",
        threadId: "thread-1",
        content: [{ type: "text", text: "Delete my brief" }],
        mode: null,
        sentAt: "2026-12-24T09:00:00Z",
        parts: [
          { kind: "step", id: "1", name: "list_schedules", done: true },
          { kind: "step", id: "2", name: "delete_schedule", done: false },
        ],
        state: { status: "waiting" },
        lastEventId: 2,
        reconnecting: false,
        contentBeforeEdit: null,
        notice: null,
      },
      Answer: ZumiAnswer,
    }),
  );

  expect(html).toContain("Looking at your schedule");
  expect(html).not.toContain("Deleting a job");
});

test("only a reply the user asked for says that it failed", () => {
  const show = (content: ContentPart[]) =>
    renderToStaticMarkup(
      createElement(RunReply, {
        run: {
          id: "run-1",
          threadId: "thread-1",
          content,
          mode: null,
          sentAt: "2026-12-24T09:00:00Z",
          parts: [],
          state: { status: "failed", reason: "failed" },
          lastEventId: 2,
          reconnecting: false,
          contentBeforeEdit: null,
          notice: null,
        },
        Answer: ZumiAnswer,
      }),
    );

  expect(show([{ type: "text", text: "Plan my day" }])).toContain(
    "Send your message again",
  );
  expect(show([])).toBe("");
});

test("a run refused at its start shows Zumi's reason as its answer", () => {
  const html = renderToStaticMarkup(
    createElement(RunReply, {
      run: {
        id: "run-1",
        threadId: "thread-1",
        content: [{ type: "text", text: "Research sync waves" }],
        mode: "research",
        sentAt: "2026-12-24T09:00:00Z",
        parts: [],
        state: {
          status: "refused",
          message: "Research is switched off, so I can't do this.",
        },
        lastEventId: 0,
        reconnecting: false,
        contentBeforeEdit: null,
        notice: null,
      },
      Answer: ZumiAnswer,
    }),
  );

  expect(html).toContain("Research is switched off, so I can&#x27;t do this.");
  expect(html).toContain("Zumi");
  expect(html).not.toContain('role="alert"');
});
