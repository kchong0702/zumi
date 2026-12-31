import { invoke } from "@tauri-apps/api/core";
import { http } from "@/shared/api/http";

export const KINDS = ["skill", "mcp"] as const;

export type Kind = (typeof KINDS)[number];

export interface Permission {
  kind: "reads" | "writes" | "runs" | "keys";
  text: string;
}

export interface MarketplaceItem {
  id: string;
  kind: Kind;
  name: string;
  description: string;
  category: string;
  version: string;
  publisher: string;
  instruction: string | null;
  transport: string | null;
  url: string | null;
  tools: string[];
  permissions: Permission[];
  status:
    | "built_in"
    | "available"
    | "active"
    | "update_available"
    | "reconnect_needed"
    | "not_set_up";
  provider: { id: string; name: string } | null;
  account: string | null;
}

export interface ConsentRequest {
  redirectUri: string;
  codeChallenge: string;
  state: string;
}

export interface Authorization {
  code: string;
  codeVerifier: string;
  redirectUri: string;
}

export const fetchItems = (signal: AbortSignal) =>
  http.get<MarketplaceItem[]>("/api/marketplace", signal);

export const addItem = (
  id: string,
  approved: { version: string; authorization?: Authorization },
) => http.put<MarketplaceItem>(`/api/marketplace/${id}`, approved);

export const removeItem = (id: string) =>
  http.delete<MarketplaceItem>(`/api/marketplace/${id}`);

export const fetchConsentPage = (id: string, request: ConsentRequest) =>
  http.post<{ url: string }>(`/api/marketplace/${id}/authorization`, request);

export const startConnection = () => invoke<ConsentRequest>("start_connection");

export const finishConnection = (state: string, url: string) =>
  invoke<Authorization>("finish_connection", { state, url });

export const cancelConnection = (state?: string) =>
  invoke<void>("cancel_connection", { state });
