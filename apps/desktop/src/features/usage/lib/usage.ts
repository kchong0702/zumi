import type { DayUsage, ModelCost } from "@/shared/api/usage";

export const AGENTS = ["researchAgent", "zumi", "memory"] as const;

interface AgentModel extends Omit<ModelCost, "agent"> {
  agent: (typeof AGENTS)[number];
}

export const totalOf = (days: DayUsage[]) => ({
  runs: days.reduce((sum, { runs }) => sum + runs, 0),
  cost: days.reduce((sum, { cost }) => sum + cost, 0),
});

export function modelsByAgent(models: ModelCost[]) {
  const merged = new Map<string, AgentModel>();

  for (const { agent: name, model, tokens, cost } of models) {
    const agent = name === "zumi" || name === "memory" ? name : "researchAgent";
    const key = `${agent} ${model}`;
    const row = merged.get(key);
    merged.set(key, {
      agent,
      model,
      tokens: tokens + (row?.tokens ?? 0),
      cost: cost + (row?.cost ?? 0),
    });
  }

  return [...merged.values()].sort(
    (one, other) => other.cost - one.cost || other.tokens - one.tokens,
  );
}

export const shortTokens = (tokens: number) =>
  tokens.toLocaleString([], {
    notation: "compact",
    maximumFractionDigits: 1,
  });

export const shortDay = (day: string) =>
  new Date(day).toLocaleDateString([], {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
