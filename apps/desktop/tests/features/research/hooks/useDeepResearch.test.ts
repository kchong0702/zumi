import { beforeEach, expect, test } from "vitest";
import { useChatStore, type RunState } from "@/features/chat/state/chatStore";
import type { PlanDecision } from "@/features/chat/api/socket";
import type { DeepResearch } from "@/features/research/api/research";
import { listResearch } from "@/features/research/hooks/useDeepResearch";

const plan: DeepResearch = {
  threadId: "thread-1",
  runId: "planning",
  status: "awaiting_approval",
  question: "Kamal or ArgoCD?",
  elapsedS: 60,
  steps: [{ question: "What does each need?", status: "open" }],
  round: 0,
  maxRounds: 3,
  note: "homelab/deploys.md",
  interruptId: "plan-1",
};

const decided = (type: "start" | "discard", state: RunState) => {
  const decision: PlanDecision = { type };
  useChatStore.getState().add([
    {
      id: "decision",
      threadId: "thread-1",
      content: [],
      mode: null,
      answer: { interruptId: "plan-1", decision },
      sentAt: "2026-12-23T09:00:00Z",
      state,
    },
  ]);
  return useChatStore.getState().runs;
};

beforeEach(() => useChatStore.getState().reset());

test("a discarded plan leaves the list, and a new plan on the same research shows", () => {
  const runs = decided("discard", { status: "answered" });
  const discarding: DeepResearch = {
    ...plan,
    runId: "decision",
    status: "running",
    interruptId: null,
  };
  const planned = { ...plan, runId: "again", interruptId: "plan-2" };

  expect(listResearch([plan], runs).listed).toEqual([]);
  expect(listResearch([discarding], runs).listed).toEqual([]);
  expect(listResearch([planned], runs).listed).toEqual([planned]);
});

test("a plan whose discard failed is listed again", () => {
  const runs = decided("discard", { status: "failed", reason: "failed" });

  expect(listResearch([plan], runs)).toEqual({
    listed: [plan],
    stopped: false,
  });
});

test("research that ended with a failed decision is reported as stopped", () => {
  const runs = decided("start", { status: "failed", reason: "failed" });

  expect(listResearch([], runs).stopped).toBe(true);
});
