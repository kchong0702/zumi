import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import RunReply from "@/features/chat/components/RunReply";
import ZumiAnswer from "@/features/chat/components/ZumiAnswer";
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
  const show = (text: string) =>
    renderToStaticMarkup(
      createElement(RunReply, {
        run: {
          id: "run-1",
          threadId: "thread-1",
          text,
          mode: null,
          sentAt: "2026-12-24T09:00:00Z",
          parts: [],
          state: { status: "failed", reason: "failed" },
          lastEventId: 2,
          reconnecting: false,
          textBeforeEdit: null,
          notice: null,
        },
        Answer: ZumiAnswer,
      }),
    );

  expect(show("Plan my day")).toContain("Send your message again");
  expect(show("")).toBe("");
});
