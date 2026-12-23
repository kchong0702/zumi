import { QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { Quiz } from "@/features/chat/api/quizzes";
import QuizCard from "@/features/chat/components/QuizCard";
import { queryClient } from "@/shared/api/queryClient";
import "@/i18n";

const right = { choice: 1, text: null, right: true, reason: "Right." };
const wrong = {
  choice: 2,
  text: null,
  right: false,
  reason: "The right answer is “Containers”.",
};
const holds = {
  question: "What does a pod hold?",
  options: ["Containers", "Machines"],
  answer: null,
};
const quiz: Quiz = {
  id: "quiz-1",
  runId: "run-1",
  topic: "Pods",
  check: false,
  questions: [holds, { question: "Why pods?", options: [], answer: null }],
  level: null,
};

const show = (changes: Partial<Quiz>) =>
  renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: queryClient },
      createElement(QuizCard, {
        quiz: { ...quiz, ...changes },
        onSent: () => undefined,
      }),
    ),
  );

test("a quiz asks one question at a time, after the ones already answered", () => {
  const first = show({});
  expect(first).toContain("question 1 of 2");
  expect(first).not.toContain("Why pods?");

  const second = show({
    questions: [
      { ...holds, answer: wrong },
      { question: "Why pods?", options: [], answer: null },
    ],
  });
  expect(second).toContain("Not quite. The right answer is “Containers”.");
  expect(second).toContain("question 2 of 2");
  expect(second).toContain('aria-label="Your answer"');
});

test("a finished quiz says how it went and the topic's level", () => {
  const questions = [
    { ...holds, answer: right },
    { ...holds, answer: right },
  ];
  expect(show({ questions, level: "known" })).toContain(
    "You got 2 of 2 right, so this topic is now Known.",
  );
});

test("an answered quick check says what it did to the topic's level", () => {
  const check = { check: true, level: "known" } as const;
  const html = show({ ...check, questions: [{ ...holds, answer: right }] });

  expect(html).toContain("Quick check on Pods · optional");
  expect(html).toContain(
    "Right. That counts like a quiz answer, so this topic is now Known.",
  );
});

test("a question from the web shows as plain text", () => {
  const html = show({
    questions: [{ ...holds, question: "<img src=x onerror=alert(1)>" }],
  });
  expect(html).not.toContain("<img");
});
