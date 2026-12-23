import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import {
  answerQuizMutationOptions,
  quizzesQueryOptions,
  reloadQuizzes,
} from "../queries/quizzes";
import type { Run } from "../state/chatStore";

export function useQuizzes(threadId: string | undefined, runs: Run[]) {
  const queryClient = useQueryClient();
  const steps = runs
    .flatMap(({ parts }) => parts)
    .filter(
      (part) =>
        part.kind === "step" &&
        part.done &&
        (part.name === "write_quiz" || part.name === "mark_quiz"),
    ).length;

  useEffect(() => {
    if (steps) void reloadQuizzes(queryClient);
  }, [queryClient, steps]);

  return useQuery({
    ...quizzesQueryOptions(threadId ?? ""),
    enabled: threadId !== undefined,
  });
}

export function useAnswerQuiz() {
  return useMutation(answerQuizMutationOptions);
}
