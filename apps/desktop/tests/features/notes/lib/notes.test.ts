import { expect, test } from "vitest";
import { levelOf, notesBySubject } from "@/features/notes/lib/notes";

const note = (path: string, title: string, subject: string | null) => ({
  path,
  title,
  subject,
  updatedAt: "2026-12-23T09:00:00Z",
  sourceCount: 0,
  experiments: [],
});

test("a note has the level of the topic named like its title or its file", () => {
  const topics = [
    { topic: "sync waves", level: "known" as const },
    { topic: "Pods", level: "fading" as const },
  ];

  expect(levelOf(note("a/one.md", "Sync Waves", "a"), topics)).toBe("known");
  expect(levelOf(note("a/pods.md", "How pods work", "a"), topics)).toBe(
    "fading",
  );
  expect(levelOf(note("a/new.md", "New", "a"), topics)).toBe("new");
});

test("notes are grouped by subject and sorted by name, with the rest apart", () => {
  const { subjects, others } = notesBySubject([
    note("b/2.md", "Two", "b"),
    note("ideas.md", "Ideas", null),
    note("a/1.md", "One", "a"),
    note("b/1.md", "Alpha", "b"),
  ]);

  expect(
    subjects.map(({ subject, notes }) => [
      subject,
      ...notes.map(({ title }) => title),
    ]),
  ).toEqual([
    ["a", "One"],
    ["b", "Alpha", "Two"],
  ]);
  expect(others.map(({ title }) => title)).toEqual(["Ideas"]);
});
