import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { isOpen, useChatStore, type Run } from "@/features/chat";
import type { DeepResearch } from "../api/research";
import { deepResearchQueryOptions } from "../queries/research";

export function listResearch(research: DeepResearch[], runs: Run[]) {
  const discards = runs.filter(
    ({ answer, state }) =>
      answer?.decision.type === "discard" && state.status !== "failed",
  );
  const lastDecision = runs.findLast(({ answer }) => answer);
  return {
    listed: research.filter(
      ({ runId, interruptId }) =>
        !discards.some(
          ({ id, answer }) =>
            id === runId || answer?.interruptId === interruptId,
        ),
    ),
    stopped:
      lastDecision?.state.status === "failed" &&
      research.every(({ threadId }) => threadId !== lastDecision.threadId),
  };
}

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

  return {
    ...research,
    starting: runs.filter((run) => run.mode === "deep_research" && isOpen(run)),
    ...listResearch(research.data ?? [], runs),
  };
}

export function useResearchActions({ threadId, runId }: DeepResearch) {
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
    failed: decided?.state.status === "failed",
    refusal:
      decided?.state.status === "refused" &&
      decided.parts
        .map((part) => (part.kind === "text" ? part.text : ""))
        .join(""),
    stopFailed:
      followed?.notice === "not_done" || followed?.state.status === "unknown",
  };
}
