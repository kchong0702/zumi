import type { UsageSummary } from "@/shared/api/usage";

export const usageOf = (
  cost: number,
  today = "2026-12-26",
  runs = 5,
): UsageSummary => ({
  days: Array.from({ length: 30 }, (_, index) => ({
    day: new Date(Date.parse(today) - (29 - index) * 86_400_000)
      .toISOString()
      .slice(0, 10),
    runs: index === 29 ? runs : 0,
    cost: index === 29 ? cost : 0,
  })),
  models: [],
  tools: [],
  topRuns: [],
  defaultRunLimit: 1,
  defaultDailyLimit: 5,
  currency: "USD",
});
