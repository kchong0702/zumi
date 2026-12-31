import type { RendererCapabilities } from "@a2ui/web_core";
import type { AgentToRendererMessage } from "@a2ui/web_core/v1_0";
import { z } from "zod";
import { http } from "@/shared/api/http";
import { pageQuery } from "./chat";

export const CARD_CATALOG_ID = "zumi-cards";

export type ApprovalMode = "ask" | "auto" | "always_approve";

export interface Preferences {
  followUp: "queue" | "steer";
  approvals: ApprovalMode;
}

export type ApprovalStatus =
  | "waiting"
  | "allowed"
  | "auto"
  | "always"
  | "denied"
  | "replaced"
  | "expired";

export interface RequestedField {
  type: "string" | "number" | "integer" | "boolean";
  title?: string;
  description?: string;
  default?: string | number | boolean;
  enum?: string[];
  enumNames?: string[];
  oneOf?: { const: string; title: string }[];
}

export type ProviderRequest = { message: string } & (
  | {
      mode: "form";
      requested_schema: {
        type: "object";
        properties: Record<string, RequestedField>;
        required?: string[];
      };
    }
  | { mode: "url"; url: string }
);

export interface Approval {
  id: string;
  runId: string;
  threadId: string;
  status: ApprovalStatus;
  card: Extract<AgentToRendererMessage, { createSurface: unknown }> | null;
}

export const approvalDecision = z.discriminatedUnion("type", [
  z.object({ type: z.literal("allow") }),
  z.object({ type: z.literal("always_allow"), tool: z.string() }),
  z.object({ type: z.literal("edit"), args: z.record(z.unknown()) }),
  z.object({ type: z.literal("deny") }),
]);

export type ApprovalDecision = z.infer<typeof approvalDecision>;

export const fetchApprovals = (
  threadId: string,
  before: string | null,
  signal: AbortSignal,
) =>
  http.get<Approval[]>(
    `/api/approvals?threadId=${threadId}&${pageQuery(before)}`,
    signal,
    {
      "A2UI-Renderer-Capabilities": JSON.stringify({
        "1.0": { supportedCatalogIds: [CARD_CATALOG_ID] },
      } satisfies RendererCapabilities),
    },
  );

export const fetchPreferences = (signal: AbortSignal) =>
  http.get<Preferences>("/api/preferences", signal);

export const savePreferences = (preferences: Partial<Preferences>) =>
  http.put<Preferences>("/api/preferences", preferences);
