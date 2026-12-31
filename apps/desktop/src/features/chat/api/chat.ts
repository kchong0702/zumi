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
  scheduled: boolean;
  createdAt: string;
}

export const PAGE_SIZE = 50;

export const openThread = (subject?: string) =>
  http.post<Thread>(
    "/api/threads",
    subject === undefined ? { kind: "general" } : { kind: "note", subject },
  );

export const pageQuery = (before: string | null) =>
  new URLSearchParams({
    limit: String(PAGE_SIZE),
    ...(before && { before }),
  });

export const fetchMessages = (
  threadId: string,
  before: string | null,
  signal: AbortSignal,
) =>
  http.get<Message[]>(
    `/api/threads/${threadId}/messages?${pageQuery(before)}`,
    signal,
  );
