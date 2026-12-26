import { queryOptions } from "@tanstack/react-query";
import { http } from "./http";

export type ApprovalMode = "ask" | "auto" | "always_approve";

export interface Preferences {
  followUp: "queue" | "steer";
  approvals: ApprovalMode;
}

export const savePreferences = (preferences: Partial<Preferences>) =>
  http.put<Preferences>("/api/preferences", preferences);

export const preferencesQueryOptions = queryOptions({
  queryKey: ["preferences"],
  queryFn: ({ signal }) => http.get<Preferences>("/api/preferences", signal),
});
