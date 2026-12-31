import { expect, test } from "vitest";
import {
  contentOf,
  filePart,
  filesOf,
  partsOf,
  textOf,
  withFileNames,
} from "@/features/chat/lib/attachments";

const SHA256 = "a".repeat(64);

test("a picture is an image part and any other file a document part", () => {
  expect(filePart("cat.png", SHA256, "image/png")).toEqual({
    type: "image",
    source: {
      type: "file",
      value: SHA256,
      provider: "zumi",
      mimeType: "image/png",
    },
    metadata: { filename: "cat.png" },
  });
  expect(
    [
      "application/pdf",
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      "text/markdown",
      "text/x-python",
    ].map((mimeType) => filePart("file", SHA256, mimeType).type),
  ).toEqual(["document", "document", "document", "document"]);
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

test("a message with only files has no text part", () => {
  const slides = filePart("a](b)[c]\n.pdf", SHA256, "application/pdf");

  expect(contentOf("", [slides])).toEqual([slides]);
  expect(textOf([slides])).toBe("");
  expect(slides.metadata.filename).toBe("a](b)[c]\n.pdf");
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
