import { http } from "@/shared/api/http";

export interface ResearchStep {
  question: string;
  status: "open" | "answered" | "not_found";
}

export interface DeepResearch {
  threadId: string;
  runId: string;
  status: "awaiting_approval" | "registering" | "pending" | "running";
  question: string;
  elapsedS: number;
  steps: ResearchStep[] | null;
  round: number | null;
  maxRounds: number | null;
  note: string | null;
  interruptId: string | null;
}

export const fetchDeepResearch = (signal: AbortSignal) =>
  http.get<DeepResearch[]>("/api/deep-research", signal);
