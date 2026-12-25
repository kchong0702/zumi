// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { act, createElement, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { expect, onTestFinished, test, vi } from "vitest";
import NoteAnswer from "@/features/notes/components/NoteAnswer";
import { NoteContext, type CitedText } from "@/features/notes/lib/noteContext";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";

vi.mock("@radix-ui/react-popover", () => {
  const Shown = ({ children }: { children: ReactNode }) => children;
  return { Root: Shown, Trigger: Shown, Portal: Shown, Content: Shown };
});

const DOCS = "src_aaaaaaaaaaaa";
const PAPER = "src_bbbbbbbbbbbb";

const openNote: CitedText = {
  content: "",
  citations: [
    {
      marker: `[${DOCS}:4]`,
      sourceId: DOCS,
      quote: "A node runs 110 pods.",
      machineRead: false,
    },
  ],
  sources: [
    {
      id: DOCS,
      title: "Node limits",
      address: "https://k8s.io/limits",
      fileId: "5e04",
    },
  ],
  visuals: [],
};

const answerOn = (note: CitedText | null, answer: string) =>
  createElement(
    QueryClientProvider,
    { client: queryClient },
    createElement(
      MemoryRouter,
      null,
      createElement(
        NoteContext,
        { value: note },
        createElement(NoteAnswer, null, answer),
      ),
    ),
  );

const show = (answer: string, note: CitedText | null = null) =>
  renderToStaticMarkup(answerOn(note, answer));

const text = (html: string) => html.replace(/<[^>]+>/g, "");

test("an answer's citations open the sources listed at its end, which is not shown itself", () => {
  const html = show(
    [
      `Pods share a network [${PAPER}:1]. A node limits them [${DOCS}:4].`,
      "",
      "Sources, as fetched:",
      `- ${PAPER}: Pods, nodes, and more, https://k8s.io/network, read 2026-12-23 09:55 UTC`,
      `- ${DOCS}: untitled, https://k8s.io/limits, read 2026-12-23 09:56 UTC`,
    ].join("\n"),
  );

  expect(text(html)).toMatch(
    /^Pods share a network 1Pods, nodes, and more.*\. A node limits them 2https:\/\/k8s\.io\/limits.*\.$/,
  );
  expect(html).toContain('href="https://k8s.io/network"');
  expect(text(html)).not.toMatch(/src_|as fetched|missing/);
});

test("a line the open note also cites shows its quote and saved copy", () => {
  const html = show(`A node limits them [${DOCS}:4].`, openNote);

  expect(html).toContain("A node runs 110 pods.");
  expect(html).toContain("Node limits");
  expect(html).toContain("Open the saved copy");
});

test("nothing in an answer or its source list runs or opens anything but a web page", () => {
  const html = show(
    [
      `<img src="https://evil.test/a.png" onerror="alert(1)"> [run](javascript:alert(1)) ![p](https://evil.test/p.png) [${DOCS}:1]`,
      "",
      "Sources, as fetched:",
      `- ${DOCS}: <script>alert(1)</script>, javascript:alert(1), read 2026-12-23 09:55 UTC`,
    ].join("\n"),
  );

  expect(html).not.toMatch(/<(script|img)|href="(?!https:)/);
});

test("an answer that is still coming types out", () => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", () => ({ matches: false }));
  const page = document.createElement("div");
  const root = createRoot(page);
  onTestFinished(() => {
    act(() => root.unmount());
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });
  const receive = (answer: string) =>
    act(() => root.render(answerOn(null, answer)));

  receive("The limit");
  receive("The limit is 110 pods on each node.");
  expect(page.textContent).toBe("The limit");

  act(() => vi.advanceTimersByTime(1000));
  expect(page.textContent).toBe("The limit is 110 pods on each node.");
});
