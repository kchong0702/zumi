import { http } from "@/shared/api/http";

export const fetchAlwaysAllowed = (signal: AbortSignal) =>
  http.get<string[]>("/api/approvals/always-allowed", signal);

export const stopAlwaysAllowing = (tool: string) =>
  http.delete<string[]>(`/api/approvals/always-allowed/${tool}`);
