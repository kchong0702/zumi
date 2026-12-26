import { queryOptions } from "@tanstack/react-query";
import { http } from "./http";

export interface DayUsage {
  day: string;
  runs: number;
  cost: number;
}

export interface ModelCost {
  agent: string;
  model: string | null;
  tokens: number;
  cost: number;
}

export interface ToolCost {
  tool: string;
  provider: string | null;
  calls: number;
  failures: number;
  cost: number | null;
}

export interface RunCost {
  runId: string;
  threadId: string;
  kind: "general" | "note" | "research" | "background";
  question: string | null;
  finishedAt: string;
  tokens: number;
  cost: number;
}

export interface UsageSummary {
  days: DayUsage[];
  models: ModelCost[];
  tools: ToolCost[];
  topRuns: RunCost[];
  defaultRunLimit: number;
  defaultDailyLimit: number;
  currency: string;
}

export const usageQueryOptions = queryOptions({
  queryKey: ["usage"],
  queryFn: ({ signal }) => http.get<UsageSummary>("/api/usage", signal),
  refetchOnWindowFocus: "always",
  refetchInterval: 60_000,
});
