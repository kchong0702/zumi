import { mockIPC } from "@tauri-apps/api/mocks";
import { fetch } from "@tauri-apps/plugin-http";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  answerQuizMutationOptions,
  quizzesQueryOptions,
} from "@/features/chat/queries/quizzes";
import { queryClient } from "@/shared/api/queryClient";
import { topicsQueryOptions } from "@/shared/api/topics";

vi.mock("@tauri-apps/plugin-http");

beforeEach(() => {
  vi.stubGlobal("window", globalThis);
  mockIPC((command) => {
    if (command === "access_token")
      return { accessToken: "app-token", expiresIn: 300 };
  });
});

afterEach(() => {
  queryClient.clear();
  vi.unstubAllGlobals();
});

test.each([
  [{ question: 1, choice: 2 }, 200],
  [{ question: 2, text: "They share storage" }, 200],
  [{ question: 1, choice: 2 }, 409],
])(
  "answering with %o reloads the quizzes and levels after a %i",
  async (answer, status) => {
    vi.mocked(fetch).mockResolvedValue(new Response("[]", { status }));
    const quizzes = quizzesQueryOptions("thread-1").queryKey;
    queryClient.setQueryData(quizzes, []);
    queryClient.setQueryData(topicsQueryOptions.queryKey, []);

    await queryClient
      .getMutationCache()
      .build(queryClient, answerQuizMutationOptions)
      .execute({ quizId: "quiz-1", answer })
      .catch(() => undefined);

    expect(fetch).toHaveBeenLastCalledWith(
      expect.stringMatching(/\/api\/quizzes\/quiz-1\/answers$/),
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify([answer]),
      }),
    );
    expect(queryClient.getQueryState(quizzes)?.isInvalidated).toBe(true);
    expect(
      queryClient.getQueryState(topicsQueryOptions.queryKey)?.isInvalidated,
    ).toBe(true);
  },
);
