import { http } from "@/shared/api/http";
import type { ContentPart } from "../lib/attachments";

export interface Thread {
  id: string;
}

export interface Message {
  id: string;
  runId: string;
  role: "user" | "assistant";
  content: string | ContentPart[];
  createdAt: string;
}

export const PAGE_SIZE = 50;

export const openThread = (subject?: string) =>
  http.post<Thread>(
    "/api/threads",
    subject === undefined ? { kind: "general" } : { kind: "note", subject },
  );

export function fetchMessages(
  threadId: string,
  before: string | null,
  signal: AbortSignal,
) {
  const page = new URLSearchParams({ limit: String(PAGE_SIZE) });
  if (before) page.set("before", before);
  return http.get<Message[]>(
    `/api/threads/${threadId}/messages?${page}`,
    signal,
  );
}
