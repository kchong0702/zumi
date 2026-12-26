import { mutationOptions, queryOptions } from "@tanstack/react-query";
import {
  preferencesQueryOptions,
  savePreferences,
  type ApprovalMode,
} from "@/shared/api/preferences";
import { fetchApprovals } from "../api/approvals";
import { fetchLoadedPages } from "./messages";

export const approvalsQueryOptions = (threadId: string) =>
  queryOptions({
    queryKey: ["approvals", threadId],
    queryFn: ({ client, signal }) =>
      fetchLoadedPages(client, threadId, (before) =>
        fetchApprovals(threadId, before, signal),
      ),
    refetchOnWindowFocus: "always",
    refetchInterval: 30_000,
  });

export const saveApprovalModeMutationOptions = mutationOptions({
  scope: { id: "preferences" },
  mutationFn: (approvals: ApprovalMode) => savePreferences({ approvals }),
  onSuccess: (preferences, _mode, _result, { client }) =>
    client.setQueryData(preferencesQueryOptions.queryKey, preferences),
});
