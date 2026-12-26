import { expect, test } from "vitest";
import {
  attachmentName,
  splitAttachments,
  withAttachments,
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
    splitAttachments(withAttachments(message.text, message.attachments)),
  ).toEqual(message);
});

test("the research agent's reference to a file stays as it is", () => {
  expect(withAttachments("Sum this up", [slides])).toBe(
    `Sum this up\n\n[slides (1).pdf](asset:${"a".repeat(64)})`,
  );
});

test("a picture is written as a Markdown image, which the agents look at", () => {
  const link = `![cat.png](asset:${"c".repeat(64)})`;

  expect(withAttachments("", [photo])).toBe(link);
  expect(withFileNames(`See ${link}`)).toBe("See cat.png");
});

test("a link the user typed in the middle stays in the text", () => {
  const content = `See [a.pdf](asset:${"a".repeat(64)}) and tell me more`;

  expect(splitAttachments(content)).toEqual({ text: content, attachments: [] });
  expect(withFileNames(content)).toBe("See a.pdf and tell me more");
});

test("a file name can't break the link", () => {
  const name = attachmentName("a](b)[c]\n.pdf");

  expect(splitAttachments(withAttachments("", [{ ...slides, name }]))).toEqual({
    text: "",
    attachments: [{ ...slides, name: "a)(b)(c) .pdf" }],
  });
});
