import { expect, test } from "vitest";
import {
  contentOf,
  filePart,
  filesOf,
  partsOf,
  textOf,
  withFileNames,
} from "@/features/chat/lib/attachments";

const slides = {
  name: "slides (1).pdf",
  sha256: "a".repeat(64),
  picture: false,
};
const notes = { name: "notes.md", sha256: "b".repeat(64), picture: false };
const photo = { name: "cat.png", sha256: "c".repeat(64), picture: true };

test.each([
  { text: "Sum this up", attachments: [slides, notes] },
  { text: "", attachments: [slides] },
  { text: "What is this?", attachments: [photo, slides] },
  { text: "First line\n\nSecond line", attachments: [notes] },
  { text: "No files", attachments: [] },
])("a message gives back its text and files: %o", (message) => {
  expect(
    [
      "application/pdf",
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      "text/markdown",
      "text/x-python",
    ].map((mimeType) => filePart("file", SHA256, mimeType).type),
  ).toEqual(["document", "document", "document", "document"]);
});

test("a picture is written as a Markdown image, which the agents look at", () => {
  const link = `![cat.png](asset:${"c".repeat(64)})`;

  expect(withAttachments("", [photo])).toBe(link);
  expect(withFileNames(`See ${link}`)).toBe("See cat.png");
});

test("a message's text comes first and its files follow", () => {
  const cat = filePart("cat.png", SHA256, "image/png");
  const slides = filePart("slides.pdf", SHA256, "application/pdf");
  const content = contentOf("What is this?", [cat, slides]);

  expect(content).toEqual([
    { type: "text", text: "What is this?" },
    cat,
    slides,
  ]);
  expect(textOf(content)).toBe("What is this?");
  expect(filesOf(content)).toEqual([cat, slides]);
});

test("a message from history written as text is one text part", () => {
  expect(partsOf("Plan my day")).toEqual([
    { type: "text", text: "Plan my day" },
  ]);
  expect(textOf("Plan my day")).toBe("Plan my day");
});

test("a file Zumi links in its own text is called by its name", () => {
  expect(
    withFileNames(`See ![cat.png](asset:${SHA256}) and tell me more`),
  ).toBe("See cat.png and tell me more");
});
