import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { isOpen, useChatStore } from "@/features/chat";
import type { DeepResearch } from "../api/research";
import { deepResearchQueryOptions } from "../queries/research";

export function useDeepResearch() {
  const queryClient = useQueryClient();
  const research = useQuery(deepResearchQueryOptions);
  const runs = useChatStore((state) => state.runs);
  const progress = runs.map(({ state }) => state.status).join();

  useEffect(() => {
    if (progress)
      void queryClient.invalidateQueries({
        queryKey: deepResearchQueryOptions.queryKey,
      });
  }, [progress, queryClient]);

  const discarded = new Set(
    runs
      .filter(
        ({ answer, state }) =>
          answer?.decision.type === "discard" && state.status !== "failed",
      )
      .map(({ threadId }) => threadId),
  );

  return {
    ...research,
    starting: runs.filter((run) => run.mode === "deep_research" && isOpen(run)),
    listed: (research.data ?? []).filter(
      ({ threadId }) => !discarded.has(threadId),
    ),
  };
}

export function useResearchActions({
  threadId,
  runId,
  interruptId,
}: DeepResearch) {
  const connected = useChatStore((state) => state.connection === "connected");
  const runs = useChatStore((state) => state.runs);
  const decided = runs.findLast(
    (run) => run.threadId === threadId && run.answer,
  );
  const followed = runs.find(({ id }) => id === runId);
  const deciding = decided && isOpen(decided) ? decided.answer?.decision : null;

  return {
    connected,
    deciding,
    failed:
      decided?.state.status === "failed" &&
      decided.answer?.interruptId === interruptId,
    stopFailed:
      followed?.notice === "not_done" || followed?.state.status === "unknown",
  };
}
