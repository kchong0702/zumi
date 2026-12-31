import { create } from "zustand";
import type { ApprovalDecision } from "../api/approvals";
import type { AgentEvent, Mode, PlanDecision, RunMessage } from "../api/socket";
import type { ContentPart } from "../lib/attachments";

export type Part =
  | {
      kind: "text";
      id: string;
      agent: string;
      text: string;
      startedAt: number;
      done: boolean;
    }
  | { kind: "step"; id: string; name: string; done: boolean };

export type Failure = "not_sent" | "lost" | "too_long" | "timeout" | "failed";

export type RunState =
  | { status: "sending" | "queued" | "running" }
  | { status: "answered" | "stopped" | "deleted" | "joined" | "waiting" }
  | { status: "refused"; message: string }
  | { status: "unknown" }
  | { status: "failed"; reason: Failure };

export interface Run {
  id: string;
  threadId: string;
  content: ContentPart[];
  mode: Mode | null;
  openNote?: string;
  answer?: { interruptId: string; decision: PlanDecision };
  approval?: { interruptId: string; decision: ApprovalDecision };
  waitingFor?: string;
  sentAt: string;
  state: RunState;
  parts: Part[];
  lastEventId: number;
  reconnecting: boolean;
  contentBeforeEdit: ContentPart[] | null;
  notice: "too_late" | "not_done" | null;
}

export type Connection = "connecting" | "connected" | "reconnecting";

export const isOpen = ({ state }: Run) =>
  state.status === "sending" ||
  state.status === "queued" ||
  state.status === "running";

export const isAsked = ({ content, approval, answer }: Run) =>
  Boolean(content.length || approval || answer);

export const isBusy = (runs: Run[], threadId: string) =>
  runs.some(
    (run) =>
      run.threadId === threadId &&
      (run.state.status === "sending" || run.state.status === "running"),
  );

const updatePart = (run: Run, id: string, update: (part: Part) => Part) => ({
  ...run,
  parts: run.parts.map((part) => (part.id === id ? update(part) : part)),
});

function finished(
  run: Run,
  event: Extract<AgentEvent, { type: "RUN_FINISHED" }>,
): RunState {
  if (event.result?.steeredInto) return { status: "joined" };
  if (event.outcome?.type === "interrupt") return { status: "waiting" };
  if (event.outcome?.type !== "cancelled") return { status: "answered" };
  return { status: run.state.status === "queued" ? "deleted" : "stopped" };
}

function failure(code?: string): Failure {
  if (code === "recursion_limit") return "too_long";
  return code === "timeout" ? "timeout" : "failed";
}

function applyEvent(run: Run, event: AgentEvent): Run {
  const running: Run = { ...run, state: { status: "running" } };
  switch (event.type) {
    case "TEXT_MESSAGE_START":
      return {
        ...running,
        parts: [
          ...run.parts,
          {
            kind: "text",
            id: event.messageId,
            agent: event.metadata.agent,
            text: "",
            startedAt: event.timestamp,
            done: false,
          },
        ],
      };
    case "TEXT_MESSAGE_CONTENT":
      return updatePart(running, event.messageId, (part) =>
        part.kind === "text"
          ? { ...part, text: part.text + event.delta }
          : part,
      );
    case "TEXT_MESSAGE_END":
      return updatePart(running, event.messageId, (part) => ({
        ...part,
        done: true,
      }));
    case "TOOL_CALL_START":
      return {
        ...running,
        parts: [
          ...run.parts,
          {
            kind: "step",
            id: event.toolCallId,
            name: event.toolCallName,
            done: false,
          },
        ],
      };
    case "TOOL_CALL_RESULT":
      return updatePart(running, event.toolCallId, (part) => ({
        ...part,
        done: true,
      }));
    case "CUSTOM":
      if (event.name === "run_queued")
        return { ...run, state: { status: "queued" } };
      return event.name === "run_resumed"
        ? { ...running, parts: run.parts.filter(({ done }) => done) }
        : running;
    case "RUN_FINISHED":
      return { ...run, state: finished(run, event) };
    case "RUN_ERROR":
      return {
        ...run,
        state: { status: "failed", reason: failure(event.code) },
      };
    default:
      return running;
  }
}

function applyMessage(run: Run, message: RunMessage): Run {
  switch (message.type) {
    case "event":
      if (message.eventId !== undefined && message.eventId <= run.lastEventId)
        return run;
      return {
        ...applyEvent(run, message.event),
        lastEventId: message.eventId ?? run.lastEventId,
        reconnecting: false,
      };
    case "status":
      return { ...run, reconnecting: message.state === "reconnecting" };
    case "error":
      if (
        message.code === "daily_limit_reached" ||
        message.code === "research_off"
      )
        return {
          ...run,
          state: { status: "refused", message: message.message },
        };
      if (
        message.code === "not_queued" ||
        (message.code === "harness_error" && run.state.status !== "sending")
      )
        return {
          ...run,
          content: run.contentBeforeEdit ?? run.content,
          contentBeforeEdit: null,
          notice: message.code === "not_queued" ? "too_late" : "not_done",
        };
      if (message.code === "run_in_progress" && run.lastEventId > 0) return run;
      if (
        message.code === "not_found" &&
        run.state.status !== "sending" &&
        run.lastEventId === 0
      )
        return { ...run, state: { status: "unknown" } };
      return {
        ...run,
        state: {
          status: "failed",
          reason: run.state.status === "sending" ? "not_sent" : "lost",
        },
      };
  }
}

interface ChatState {
  connection: Connection;
  mode: Mode;
  runs: Run[];
  setMode: (mode: Mode) => void;
  setConnection: (connection: Connection) => void;
  add: (
    runs: Pick<
      Run,
      | "id"
      | "threadId"
      | "content"
      | "mode"
      | "answer"
      | "approval"
      | "waitingFor"
      | "sentAt"
      | "state"
    >[],
  ) => void;
  edit: (runId: string, content: ContentPart[]) => void;
  act: (runId: string) => void;
  receive: (message: RunMessage) => void;
  reset: () => void;
}

const initialState = {
  connection: "connecting" as Connection,
  mode: "normal" as Mode,
  runs: [] as Run[],
};

const withRun = (
  runs: Run[],
  runId: string | undefined,
  update: (run: Run) => Run,
) => runs.map((run) => (run.id === runId ? update(run) : run));

export const useChatStore = create<ChatState>()((set) => ({
  ...initialState,
  setMode: (mode) => set({ mode }),
  setConnection: (connection) => set({ connection }),
  add: (added) =>
    set(({ runs }) => ({
      runs: [
        ...runs,
        ...added.map((run) => ({
          ...run,
          parts: [],
          lastEventId: 0,
          reconnecting: false,
          contentBeforeEdit: null,
          notice: null,
        })),
      ],
    })),
  edit: (runId, content) =>
    set(({ runs }) => ({
      runs: withRun(runs, runId, (run) => ({
        ...run,
        content,
        contentBeforeEdit: run.content,
        notice: null,
      })),
    })),
  act: (runId) =>
    set(({ runs }) => ({
      runs: withRun(runs, runId, (run) => ({
        ...run,
        contentBeforeEdit: null,
        notice: null,
      })),
    })),
  receive: (message) =>
    set(({ runs }) => ({
      runs: withRun(runs, message.runId, (run) => applyMessage(run, message)),
    })),
  reset: () => set(initialState),
}));
