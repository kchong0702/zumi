import ReconnectingWebSocket from "partysocket/ws";
import { queryClient } from "@/shared/api/queryClient";
import {
  RENEW_BEFORE_MS,
  currentSession,
  sessionQueryOptions,
} from "@/shared/api/session";
import { CHANNEL_SERVICE_URL } from "@/shared/config";

import type { ContentPart } from "../lib/attachments";
import type { ApprovalDecision } from "./approvals";

export type Mode = "normal" | "research" | "deep_research";

export type PlanDecision =
  | { type: "start" }
  | { type: "edit"; change: string }
  | { type: "discard" };

export type AppMessage =
  | {
      type: "message";
      id: string;
      content: ContentPart[];
      threadId: string;
      mode: Mode;
      openNote?: string;
      timezone: string;
      interruptId?: string;
    }
  | {
      type: "decide_approval";
      id: string;
      threadId: string;
      interruptId: string;
      decision: ApprovalDecision;
    }
  | {
      type: "decide_plan";
      id: string;
      threadId: string;
      interruptId: string;
      decision: PlanDecision;
    }
  | { type: "resume"; runId: string; lastEventId: number }
  | { type: "edit"; runId: string; content: ContentPart[] }
  | { type: "cancel" | "delete" | "send_now"; runId: string };

interface EventContext {
  timestamp: number;
  metadata: { agent: string };
}

export type AgentEvent = EventContext &
  (
    | { type: "RUN_STARTED"; threadId: string }
    | {
        type: "RUN_FINISHED";
        outcome?: { type: string };
        result?: { steeredInto?: string; refused?: string };
      }
    | { type: "RUN_ERROR"; code?: string }
    | { type: "TEXT_MESSAGE_START" | "TEXT_MESSAGE_END"; messageId: string }
    | { type: "TEXT_MESSAGE_CONTENT"; messageId: string; delta: string }
    | { type: "TOOL_CALL_START"; toolCallId: string; toolCallName: string }
    | { type: "TOOL_CALL_RESULT"; toolCallId: string }
    | { type: "CUSTOM"; name: string }
  );

export type RunMessage =
  | { type: "event"; runId: string; eventId?: number; event: AgentEvent }
  | { type: "status"; runId: string; state: "reconnecting" | "reconnected" }
  | {
      type: "error";
      runId?: string;
      code: "daily_limit_reached" | "research_off" | (string & {});
      message: string;
    };

interface SocketHandlers {
  onReady: () => void;
  onDrop: () => void;
  onMessage: (message: RunMessage) => void;
}

export const MAX_TEXT_LENGTH = 8_000;

const TOKEN_REFUSED = 4401;

export function openSocket({ onReady, onDrop, onMessage }: SocketHandlers) {
  let renewal: number | undefined;
  const socket = new ReconnectingWebSocket(
    async () => {
      await currentSession();
      return CHANNEL_SERVICE_URL;
    },
    [],
    { minReconnectionDelay: 1_000 },
  );

  const authenticate = async () => {
    try {
      const { accessToken, expiresAt } = await currentSession();
      if (socket.readyState !== socket.OPEN) return;
      socket.send(JSON.stringify({ type: "auth", token: accessToken }));
      renewal = window.setTimeout(
        () => void authenticate(),
        expiresAt - RENEW_BEFORE_MS - Date.now(),
      );
    } catch {
      if (socket.shouldReconnect) socket.reconnect();
    }
  };

  socket.addEventListener("open", () => void authenticate());
  socket.addEventListener("message", ({ data }) => {
    const message: RunMessage | { type: "ready" } = JSON.parse(data);
    if (message.type === "ready") onReady();
    else onMessage(message);
  });
  socket.addEventListener("close", ({ code }) => {
    clearTimeout(renewal);
    if (code === TOKEN_REFUSED)
      void queryClient.invalidateQueries({
        queryKey: sessionQueryOptions.queryKey,
        refetchType: "none",
      });
    onDrop();
  });

  return {
    send: (message: AppMessage) => socket.send(JSON.stringify(message)),
    close: () => socket.close(),
  };
}
