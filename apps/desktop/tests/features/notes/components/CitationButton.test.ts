import { createElement, type ReactNode } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test, vi } from "vitest";
import type { Note } from "@/features/notes/api/notes";
import CitationButton from "@/features/notes/components/CitationButton";
import { NoteContext } from "@/features/notes/lib/noteContext";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";

vi.mock("@radix-ui/react-popover", () => {
  const Shown = ({ children }: { children: ReactNode }) => children;
  return { Root: Shown, Trigger: Shown, Portal: Shown, Content: Shown };
});

const DOCS = "src_aaaaaaaaaaaa";
const PAPER = "src_bbbbbbbbbbbb";

const source = (id: string, title: string, address: string) => ({
  id,
  kind: "page" as const,
  title,
  address,
  author: null,
  licence: null,
  foundBy: "agent" as const,
  fetchedAt: "2026-12-01T00:00:00Z",
  checkedAt: null,
  fileId: null,
});

const note: Note = {
  path: "Kubernetes/Pods.md",
  subject: "Kubernetes",
  title: "Pods",
  updatedAt: "2026-12-23T09:00:00Z",
  sourceCount: 2,
  experiments: [],
  content: "",
  citations: [
    {
      marker: `[${PAPER}:1]`,
      sourceId: PAPER,
      quote: "Pods share a network.",
      machineRead: false,
    },
    {
      marker: `[${DOCS}:4]`,
      sourceId: DOCS,
      quote: "A node runs 110 pods.",
      machineRead: false,
    },
    {
      marker: `[${PAPER}:9]`,
      sourceId: PAPER,
      quote: null,
      machineRead: false,
    },
  ],
  sources: [
    source(DOCS, "Node limits", "https://k8s.io/limits"),
    source(PAPER, "Pod networking", "https://k8s.io/network"),
  ],
  visuals: [],
};

const open = (marker: string) =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(
        NoteContext,
        { value: note },
        createElement(CitationButton, { marker }),
      ),
    ),
  );

test("a citation opens its own quote and its own source", () => {
  const paper = open(`[${PAPER}:1]`);
  expect(paper).toContain("Pods share a network.");
  expect(paper).toContain("Pod networking");
  expect(paper).toContain('href="https://k8s.io/network"');
  expect(paper).not.toMatch(/110 pods|Node limits|limits"/);

  const docs = open(`[${DOCS}:4]`);
  expect(docs).toContain("A node runs 110 pods.");
  expect(docs).toContain("Node limits");
  expect(docs).toContain('href="https://k8s.io/limits"');
});

test("a citation whose quote is gone says so and still names its source", () => {
  const html = open(`[${PAPER}:9]`);
  expect(html).toContain("The quote is missing.");
  expect(html).toContain("Pod networking");
});
