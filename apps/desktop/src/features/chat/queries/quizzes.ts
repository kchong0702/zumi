import {
  mutationOptions,
  queryOptions,
  type QueryClient,
} from "@tanstack/react-query";
import { topicsQueryOptions } from "@/shared/api/topics";
import { answerQuiz, fetchQuizzes } from "../api/quizzes";

export const quizzesQueryOptions = (threadId: string) =>
  queryOptions({
    queryKey: ["quizzes", threadId],
    queryFn: ({ signal }) => fetchQuizzes(threadId, signal),
    refetchOnWindowFocus: "always",
  });

export const reloadQuizzes = (client: QueryClient) =>
  Promise.all([
    client.invalidateQueries({ queryKey: ["quizzes"] }),
    client.invalidateQueries({ queryKey: topicsQueryOptions.queryKey }),
  ]);

export const answerQuizMutationOptions = mutationOptions({
  mutationFn: answerQuiz,
  onSettled: (_data, _error, _answer, _result, { client }) =>
    reloadQuizzes(client),
});
