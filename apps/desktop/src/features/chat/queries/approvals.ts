import { mutationOptions, queryOptions } from "@tanstack/react-query";
import {
  fetchApprovals,
  fetchPreferences,
  savePreferences,
  type ApprovalMode,
} from "../api/approvals";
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

export const preferencesQueryOptions = queryOptions({
  queryKey: ["preferences"],
  queryFn: ({ signal }) => fetchPreferences(signal),
});

export const saveApprovalModeMutationOptions = mutationOptions({
  mutationFn: (approvals: ApprovalMode) => savePreferences({ approvals }),
  onSuccess: (preferences, _mode, _result, { client }) =>
    client.setQueryData(preferencesQueryOptions.queryKey, preferences),
});
