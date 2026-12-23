import { expect, test } from "vitest";
import { languageOf } from "@/features/experiments/lib/languages";

test.each([
  ["main.py", "python"],
  ["native/softmax.c", "c"],
  ["native/softmax.h", "c"],
  ["native/softmax.cpp", "cpp"],
  ["native/softmax.cu", "cuda"],
  ["native/lib.RS", "rust"],
  ["README.md", "markdown"],
  ["requirements.txt", "text"],
  ["Makefile", "text"],
])("%s is written in %s", (path, language) => {
  expect(languageOf(path)).toBe(language);
});
