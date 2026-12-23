import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test } from "vitest";
import type { Note } from "@/features/notes/api/notes";
import NoteBody from "@/features/notes/components/NoteBody";
import SourceList from "@/features/notes/components/SourceList";
import { notesQueryOptions, type ListedNote } from "@/shared/api/notes";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";

const DOCS = "src_aaaaaaaaaaaa";
const PAPER = "src_bbbbbbbbbbbb";

const listed: ListedNote = {
  path: "Kubernetes/Pods.md",
  subject: "Kubernetes",
  title: "Pods",
  updatedAt: "2026-12-23T09:00:00Z",
  sourceCount: 2,
  experiments: [],
};

const noteWith = (content: string, parts: Partial<Note> = {}): Note => ({
  ...listed,
  content,
  citations: [],
  sources: [],
  visuals: [],
  ...parts,
});

const render = (component: typeof NoteBody | typeof SourceList, note: Note) =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(MemoryRouter, null, createElement(component, { note })),
    ),
  );

const text = (html: string) => html.replace(/<[^>]+>/g, "");

const show = (content: string, parts?: Partial<Note>) =>
  render(NoteBody, noteWith(content, parts));

afterEach(() => queryClient.clear());

test("nothing in a note runs, loads from the web or opens anything but a web page", () => {
  const html = show(
    [
      "<script>alert(1)</script>",
      '<img src="https://evil.test/a.png" onerror="alert(1)">',
      '<iframe src="https://evil.test"></iframe>',
      "[run](javascript:alert(1)) [file](file:///etc/passwd) [docs](https://k8s.io/docs)",
      "![track](https://evil.test/pixel.png)",
      "$\\href{javascript:alert(1)}{x}$",
    ].join("\n\n"),
  );

  expect(html).not.toMatch(/<(script|img|iframe)|onerror|href="(?!https:)/);
  expect(html).toContain('href="https://k8s.io/docs"');
});

test("citations are numbered by source in the order they are first cited", () => {
  const cite = (sourceId: string, line: number) => ({
    marker: `[${sourceId}:${line}]`,
    sourceId,
    quote: "A line",
    machineRead: false,
  });
  const html = show(
    `One [${PAPER}:1]. Two [${DOCS}:4]. Three [${PAPER}:9]. \`[${DOCS}:4]\``,
    { citations: [cite(PAPER, 1), cite(DOCS, 4), cite(PAPER, 9)] },
  );

  expect(text(html)).toBe(`One 1. Two 2. Three 1. [${DOCS}:4]`);
});

test("a cited source with no details keeps its number in the list", () => {
  const html = render(
    SourceList,
    noteWith("", {
      citations: [
        { marker: "", sourceId: DOCS, quote: null, machineRead: false },
        { marker: "", sourceId: PAPER, quote: null, machineRead: false },
      ],
      sources: [
        {
          id: PAPER,
          kind: "pdf",
          title: null,
          address: "asset:5e04",
          author: null,
          licence: null,
          foundBy: "user",
          fetchedAt: "2026-12-01T00:00:00Z",
          checkedAt: null,
          fileId: "5e04",
        },
      ],
    }),
  );

  const items = html.split("<li>").slice(1).map(text);
  expect(items).toHaveLength(2);
  expect(items[0]).toBe("The details of this source are missing.");
  expect(items[1]).toContain("A file you added");
  expect(items[1]).toContain("Open the saved copy");
  expect(items[1]).not.toContain("Open the source");
});

test("maths is drawn, and amounts of money stay as written", () => {
  const html = show(
    "Scores divide by $\\sqrt{d}$. It costs $5 to $10 a month.",
  );

  expect(html).toContain('class="katex"');
  expect(text(html)).toContain("It costs $5 to $10 a month.");
});

test("a $$ equation is shown apart, on one line or on its own lines", () => {
  expect(show("$$E = mc^2$$")).toContain("katex-display");
  expect(show("$$\nE = mc^2\n$$")).toContain("katex-display");
});

test("maths that can't be drawn shows as written", () => {
  expect(text(show("$\\notacommand{x}$"))).toContain("\\notacommand");
});

test("a link to a note opens it, by path or by name, and one to no note is text", () => {
  queryClient.setQueryData(notesQueryOptions.queryKey, [
    listed,
    { ...listed, path: "Argo CD/Sync waves.md" },
  ]);
  const html = show(
    "[[kubernetes/pods]] [[Sync waves#Order|waves]] [[Gone|old page]] [[ods]]",
  );

  expect(html).toContain('href="/notes/Kubernetes/Pods.md"');
  expect(html).toContain('href="/notes/Argo%20CD/Sync%20waves.md"');
  expect(html.match(/<a /g)).toHaveLength(2);
  expect(text(html)).toBe("kubernetes/pods waves old page ods");
});

test("a picture whose file is gone says so", () => {
  expect(text(show("![[media/gone.png|400]]"))).toBe(
    "“media/gone.png” is missing from your notes.",
  );
});

test("a video part opens YouTube at its start", () => {
  const html = show(
    '<iframe src="https://www.youtube-nocookie.com/embed/kCc8FmEb1nY?start=3730&end=3870"></iframe>\n\n> [1:02:10] The scores',
  );

  expect(html).toContain(
    'href="https://www.youtube.com/watch?v=kCc8FmEb1nY&amp;t=3730s"',
  );
  expect(text(html)).toContain("1:02:10 – 1:04:30");
});

test("a callout shows its title and text without its marker", () => {
  const html = show("> [!warning] The source changed\n> It says 110 now.");

  expect(text(html).trim().split(/\n+/)).toEqual([
    "The source changed",
    "It says 110 now.",
  ]);
});

test("a callout keeps the code, bold and citations of its title on one line", () => {
  const html = show(
    `> [!warning] The \`port\` changed **now** [${DOCS}:4]\n> It is 443.`,
    {
      citations: [
        {
          marker: `[${DOCS}:4]`,
          sourceId: DOCS,
          quote: "443",
          machineRead: false,
        },
      ],
    },
  );

  expect(text(html).trim().split(/\n+/)).toEqual([
    "The port changed now 1",
    "It is 443.",
  ]);
});

test("a claim whose source changed is highlighted, with its formatting and citation", () => {
  const html = show(
    `A node is a machine. ==[outdated] It holds **100** pods [${DOCS}:4].== Next.`,
    {
      citations: [
        {
          marker: `[${DOCS}:4]`,
          sourceId: DOCS,
          quote: "110",
          machineRead: false,
        },
      ],
    },
  );

  expect(text(html)).toBe(
    "A node is a machine. Outdated: It holds 100 pods 1. Next.",
  );
  expect(text(/<mark.*<\/mark>/.exec(html)?.[0] ?? "")).toBe(
    "Outdated: It holds 100 pods 1.",
  );
});

test("an experiment's result shows without the ids it is filed under", () => {
  const html = show(
    [
      "> [!experiment] Experiment · supported",
      ">",
      "> | Metric | Result |",
      "> | --- | --- |",
      "> | accuracy | 0.93 [run_12:accuracy] |",
      ">",
      "> run_12 · Python · sandbox · 1.2 s",
    ].join("\n"),
  );

  expect(html).toContain("<td>0.93</td>");
  expect(text(html)).toContain("Python · sandbox · 1.2 s");
  expect(html).not.toContain("run_12");
});

test("a note shown inside another is a link to it", () => {
  queryClient.setQueryData(notesQueryOptions.queryKey, [listed]);

  expect(show("![[Kubernetes/Pods]]")).toContain(
    'href="/notes/Kubernetes/Pods.md"',
  );
});

test("front matter and comments stay out of the note", () => {
  expect(
    text(show("---\ntags: [k8s]\n---\n\n# Pods\n\n<!-- hidden -->\n\nText")),
  ).toMatch(/^Pods\s+Text$/);
});

test("an experiment's result says when the user edited its code since", () => {
  const note = [
    "<!-- experiment modulo-hits -->",
    "> [!experiment] Experiment · supported",
    "> **Claim:** Nine in ten.",
    "<!-- /experiment modulo-hits -->",
  ].join("\n");
  const experiment = {
    runs: [],
    scriptPath: "main.py",
    output: "",
    edited: true,
    editedFiles: ["main.py"],
  };
  const key = ["experiment", "modulo-hits"];

  queryClient.setQueryData(key, experiment);
  expect(show(note)).toMatch(
    /href="\/experiments\/modulo-hits"[^>]*>Edited by you, run again to update</,
  );
  expect(text(show(note))).toContain("Nine in ten.");

  queryClient.setQueryData(key, { ...experiment, edited: false });
  expect(show(note)).not.toContain("Edited by you");
});
