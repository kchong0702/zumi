import type { Approval } from "@/features/chat/api/approvals";

type Details = Pick<Approval, "status"> & {
  tool: string;
  args: Record<string, unknown>;
  target: Record<string, unknown> | null;
  reason: string | null;
  question: { provider: string; title: string; message: string } | null;
};

const event = (name: string, context = {}) => ({ event: { name, context } });

const waitingFor = {
  allow: event("allow"),
  alwaysAllow: event("always_allow", { tool: "gmail_send_message" }),
  edited: { "@path": "/edited" },
  edit: event("edit", { args: { "@path": "/edited" } }),
  deny: event("deny"),
};

export function approvalOf(
  details: Partial<Details> = {},
  answers: Record<string, unknown> = waitingFor,
): Approval {
  const dataModel: Details = {
    tool: "gmail_send_message",
    args: {},
    target: null,
    reason: null,
    question: null,
    status: "waiting",
    ...details,
  };
  return {
    id: "approval-1",
    runId: "run-1",
    threadId: "general",
    status: dataModel.status,
    card: {
      version: "1.0",
      createSurface: {
        surfaceId: "approval-1",
        catalogId: "zumi-cards",
        components: [
          {
            id: "root",
            component: "ApprovalCard",
            ...Object.fromEntries(
              Object.keys(dataModel).map((name) => [
                name,
                { "@path": `/${name}` },
              ]),
            ),
            ...(dataModel.status === "waiting" && answers),
          },
        ],
        dataModel,
      },
    },
  };
}
