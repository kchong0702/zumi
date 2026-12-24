import { http } from "@/shared/api/http";
import { pageQuery } from "./chat";

export type ApprovalMode = "auto" | "manual";

export interface Preferences {
  followUp: "queue" | "steer";
  approvals: ApprovalMode;
}

export interface Approval {
  id: string;
  runId: string;
  threadId: string;
  tool: string;
  args: Record<string, unknown>;
  details: string | null;
  canAlwaysAllow: boolean;
  status:
    | "waiting"
    | "allowed"
    | "auto"
    | "always"
    | "denied"
    | "replaced"
    | "expired";
}

export type ApprovalDecision =
  | { type: "allow" }
  | { type: "always_allow" }
  | { type: "edit"; args: Record<string, unknown> }
  | { type: "deny" };

export const fetchApprovals = (
  threadId: string,
  before: string | null,
  signal: AbortSignal,
) =>
  http.get<Approval[]>(
    `/api/approvals?threadId=${threadId}&${pageQuery(before)}`,
    signal,
  );

export const fetchPreferences = (signal: AbortSignal) =>
  http.get<Preferences>("/api/preferences", signal);

export const savePreferences = (preferences: Partial<Preferences>) =>
  http.put<Preferences>("/api/preferences", preferences);
