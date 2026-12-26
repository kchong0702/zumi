import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { usageQueryOptions } from "@/shared/api/usage";
import type { Message } from "../api/chat";
import { partsOf } from "../lib/attachments";
import type { Approval } from "../api/approvals";
import type { Experiment } from "../api/experiments";
import type { Quiz } from "../api/quizzes";
import {
  sendMessageMutationOptions,
  threadQueryOptions,
} from "../queries/chat";
import { reloadExperiments } from "../queries/experiments";
import { messagesQueryOptions } from "../queries/messages";
import { isAsked, isOpen, useChatStore, type Run } from "../state/chatStore";
import { connect, followUnanswered } from "../state/connection";
import { useApprovals } from "./useApprovals";
import { useExperiments } from "./useExperiments";
import { useQuizzes } from "./useQuizzes";

export type Entry =
  | { kind: "message"; message: Message }
  | { kind: "run"; run: Run }
  | { kind: "experiment"; experiment: Experiment }
  | { kind: "quiz"; quiz: Quiz }
  | { kind: "approval"; approval: Approval };

export function conversationOf(
  threadId: string | undefined,
  messages: Message[],
  allRuns: Run[],
  experiments: Experiment[],
  quizzes: Quiz[],
  approvals: Approval[],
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
    else if (run.state.status !== "unknown") {
      const asked = messages.find(
        ({ runId, role }) => runId === run.id && role === "user",
      );
      byRun.set(run.id, [
        {
          kind: "run",
          run:
            isAsked(run) || !asked
              ? run
              : {
                  ...run,
                  content: partsOf(asked.content),
                  sentAt: asked.createdAt,
                },
        },
      ]);
    }
  }
  for (const experiment of experiments)
    byRun.get(experiment.runId)?.push({ kind: "experiment", experiment });
  for (const quiz of quizzes)
    byRun.get(quiz.runId)?.push({ kind: "quiz", quiz });
  const unplaced: Entry[] = [];
  for (const approval of approvals) {
    const entry: Entry = { kind: "approval", approval };
    const entries = byRun.get(approval.runId);
    if (entries) entries.push(entry);
    else if (approval.status === "waiting") unplaced.push(entry);
  }
  return {
    entries: [...byRun.values(), unplaced].flat(),
    running: runs.find(({ state }) => state.status === "running"),
    sending: runs.some(({ state }) => state.status === "sending"),
  };
}

export function useChatConnection() {
  const queryClient = useQueryClient();
  const ended = useChatStore(
    ({ runs }) => runs.filter((run) => !isOpen(run)).length,
  );

  useEffect(connect, []);

  useEffect(() => {
    if (ended)
      void queryClient.invalidateQueries({
        queryKey: usageQueryOptions.queryKey,
      });
  }, [ended, queryClient]);
}

export function useSendMessage() {
  return useMutation(sendMessageMutationOptions);
}

export function useConversation(subject?: string) {
  const queryClient = useQueryClient();
  const thread = useQuery(threadQueryOptions(subject));
  const threadId = thread.data?.id;
  const history = useInfiniteQuery({
    ...messagesQueryOptions(threadId ?? ""),
    enabled: threadId !== undefined,
  });
  const runs = useChatStore((state) => state.runs);
  const experiments = useExperiments(threadId, runs);
  const quizzes = useQuizzes(threadId, runs);
  const approvals = useApprovals(
    subject === undefined ? threadId : undefined,
    runs,
  );
  const newest = history.data?.pages[0];
  const conversation = useMemo(
    () =>
      conversationOf(
        threadId,
        [...(history.data?.pages ?? [])].reverse().flat(),
        runs,
        experiments.data ?? [],
        quizzes.data ?? [],
        approvals.data ?? [],
      ),
    [
      history.data,
      experiments.data,
      quizzes.data,
      approvals.data,
      runs,
      threadId,
    ],
  );

  useEffect(() => {
    if (threadId && newest) followUnanswered(threadId, newest);
  }, [newest, threadId]);

  const loaded = history.data?.pageParams;

  useEffect(() => {
    if (!loaded || loaded.length === 1) return;
    void queryClient.invalidateQueries({ queryKey: ["approvals"] });
    void reloadExperiments(queryClient);
  }, [loaded, queryClient]);

  const { refetch } = history;
  const started = runs.findLast(
    (run) => run.threadId === threadId && !isAsked(run),
  )?.id;

  useEffect(() => {
    if (started) void refetch();
  }, [refetch, started]);

  return {
    ...conversation,
    history,
    experiments,
    quizzes,
    approvals,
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

export function useSteadyScroll() {
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);

  useEffect(() => {
    const list = scroller?.firstElementChild;
    if (!scroller || !list) return;
    let reading: { item: Element; top: number } | undefined;
    const remember = () => {
      const { bottom } = scroller.getBoundingClientRect();
      const item = [...list.children].findLast((child) => {
        const { height, top } = child.getBoundingClientRect();
        return height > 0 && top < bottom;
      });
      reading = item && { item, top: item.getBoundingClientRect().top };
    };
    const observer = new ResizeObserver(() => {
      if (reading?.item.isConnected && scroller.scrollTop < 0)
        scroller.scrollTop +=
          reading.item.getBoundingClientRect().top - reading.top;
      remember();
    });
    observer.observe(list);
    scroller.addEventListener("scroll", remember, { passive: true });
    return () => {
      observer.disconnect();
      scroller.removeEventListener("scroll", remember);
    };
  }, [scroller]);

  return [scroller, setScroller] as const;
}
