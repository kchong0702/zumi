import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Message } from "../api/chat";
import type { Quiz } from "../api/quizzes";
import {
  messagesQueryOptions,
  sendMessageMutationOptions,
  threadQueryOptions,
} from "../queries/chat";
import { useChatStore, type Run } from "../state/chatStore";
import { connect, followUnanswered } from "../state/connection";
import { useQuizzes } from "./useQuizzes";

export type Entry =
  | { kind: "message"; message: Message }
  | { kind: "run"; run: Run }
  | { kind: "quiz"; quiz: Quiz };

export function conversationOf(
  threadId: string | undefined,
  messages: Message[],
  allRuns: Run[],
  quizzes: Quiz[],
) {
  const runs = allRuns.filter((run) => run.threadId === threadId);
  const byRun = new Map<string, Entry[]>();
  for (const message of messages)
    byRun.set(message.runId, [
      ...(byRun.get(message.runId) ?? []),
      { kind: "message", message },
    ]);
  for (const run of runs) {
    if (run.state.status === "deleted") byRun.delete(run.id);
    else if (run.state.status !== "unknown")
      byRun.set(run.id, [{ kind: "run", run }]);
  }
  for (const quiz of quizzes)
    byRun.get(quiz.runId)?.push({ kind: "quiz", quiz });
  return {
    entries: [...byRun.values()].flat(),
    running: runs.find(({ state }) => state.status === "running"),
    sending: runs.some(({ state }) => state.status === "sending"),
  };
}

export function useChatConnection() {
  useEffect(connect, []);
}

export function useSendMessage() {
  return useMutation(sendMessageMutationOptions);
}

export function useConversation(subject?: string) {
  const thread = useQuery(threadQueryOptions(subject));
  const threadId = thread.data?.id;
  const history = useInfiniteQuery({
    ...messagesQueryOptions(threadId ?? ""),
    enabled: threadId !== undefined,
  });
  const runs = useChatStore((state) => state.runs);
  const quizzes = useQuizzes(threadId, runs);
  const newest = history.data?.pages[0];
  const conversation = useMemo(
    () =>
      conversationOf(
        threadId,
        [...(history.data?.pages ?? [])].reverse().flat(),
        runs,
        quizzes.data ?? [],
      ),
    [history.data, quizzes.data, runs, threadId],
  );

  useEffect(() => {
    if (threadId && newest) followUnanswered(threadId, newest);
  }, [newest, threadId]);

  return {
    ...conversation,
    history,
    quizzes,
    error: thread.error ?? history.error,
    retry: () => void (thread.error ? thread : history).refetch(),
  };
}

export function useOlderMessages({
  hasNextPage,
  isFetchNextPageError,
  fetchNextPage,
}: ReturnType<typeof useConversation>["history"]) {
  const [sentinel, setSentinel] = useState<HTMLElement | null>(null);

  useEffect(() => {
    if (!sentinel || !hasNextPage || isFetchNextPageError) return;
    const observer = new IntersectionObserver(([seen]) => {
      if (seen?.isIntersecting) void fetchNextPage({ cancelRefetch: false });
    });
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [fetchNextPage, hasNextPage, isFetchNextPageError, sentinel]);

  return setSentinel;
}

export function useSteadyScroll({
  entries,
  history,
}: Pick<ReturnType<typeof useConversation>, "entries" | "history">) {
  const scroller = useRef<HTMLDivElement>(null);
  const measured = useRef({ height: 0, pages: 0 });
  const pages = history.data?.pages.length ?? 0;

  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const grown = element.scrollHeight - measured.current.height;
    if (element.scrollTop < 0 && pages === measured.current.pages)
      element.scrollTop -= grown;
    measured.current = { height: element.scrollHeight, pages };
  }, [entries, pages]);

  return scroller;
}
