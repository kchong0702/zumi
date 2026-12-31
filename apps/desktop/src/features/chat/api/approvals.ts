import { http } from "@/shared/api/http";
import { pageQuery } from "./chat";

export type ApprovalMode = "ask" | "auto" | "always_approve";

export interface Preferences {
  followUp: "queue" | "steer";
  approvals: ApprovalMode;
}

export interface ApprovalQuestion {
  provider: string;
  title: string;
  message: string;
  choices: { value: string; label: string; kind: "once" | "always" | "deny" }[];
}

export interface Approval {
  id: string;
  runId: string;
  threadId: string;
  tool: string;
  args: Record<string, unknown>;
  target: Record<string, unknown> | null;
  reason: string | null;
  question: ApprovalQuestion | null;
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
  | { type: "deny" }
  | { type: "choose"; choice: string };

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
