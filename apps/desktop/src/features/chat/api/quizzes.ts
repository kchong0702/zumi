import { http } from "@/shared/api/http";

export interface QuizQuestion {
  question: string;
  options: string[];
  answer: {
    choice: number | null;
    text: string | null;
    right: boolean;
    reason: string;
  } | null;
}

export interface Quiz {
  id: string;
  runId: string;
  topic: string;
  check: boolean;
  questions: QuizQuestion[];
  level: "known" | "new" | null;
}

export const fetchQuizzes = (threadId: string, signal: AbortSignal) =>
  http.get<Quiz[]>(`/api/quizzes?threadId=${threadId}`, signal);

export type QuizAnswer = { question: number } & (
  | { choice: number }
  | { text: string }
);

export const answerQuiz = ({
  quizId,
  answer,
}: {
  quizId: string;
  answer: QuizAnswer;
}) => http.post(`/api/quizzes/${quizId}/answers`, [answer]);
