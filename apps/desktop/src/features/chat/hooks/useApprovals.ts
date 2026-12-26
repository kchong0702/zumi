import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useEffect } from "react";
import type { Approval } from "../api/approvals";
import { approvalsQueryOptions } from "../queries/approvals";
import { isBusy, useChatStore, type Run } from "../state/chatStore";

export function useApprovals(threadId: string | undefined, runs: Run[]) {
  const queryClient = useQueryClient();
  const progress = runs.map(({ state }) => state.status).join();

  useEffect(() => {
    if (progress)
      void queryClient.invalidateQueries({ queryKey: ["approvals"] });
  }, [progress, queryClient]);

  return useQuery({
    ...approvalsQueryOptions(threadId ?? ""),
    enabled: threadId !== undefined,
  });
}

export const ApprovalState = createContext({ busy: true, failed: false });

export function useApprovalState({ id, threadId }: Approval) {
  const connected = useChatStore((state) => state.connection === "connected");
  const busy = useChatStore((state) => isBusy(state.runs, threadId));
  const decided = useChatStore((state) =>
    state.runs.findLast((run) => run.approval?.interruptId === id),
  );

  return {
    busy: !connected || busy,
    failed: decided?.state.status === "failed",
  };
}
