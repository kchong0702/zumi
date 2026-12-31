import type { ApprovalDecision } from "../api/approvals";
import type { Message } from "../api/chat";
import {
  openSocket,
  type AppMessage,
  type Mode,
  type PlanDecision,
} from "../api/socket";
import { partsOf, type ContentPart } from "../lib/attachments";
import { isOpen, useChatStore, type Run } from "./chatStore";

let socket: ReturnType<typeof openSocket> | null = null;

const send = (message: AppMessage) => {
  if (useChatStore.getState().connection === "connected") socket?.send(message);
};

const resume = ({ id, lastEventId }: Pick<Run, "id" | "lastEventId">) =>
  send({ type: "resume", runId: id, lastEventId });

function post(run: Run) {
  const { id, threadId, content, mode, openNote, answer, approval } = run;
  if (answer) send({ type: "decide_plan", id, threadId, ...answer });
  else if (approval)
    send({
      type: "decide_approval",
      id,
      threadId,
      ...approval,
    });
  else
    send({
      type: "message",
      id,
      content,
      threadId,
      mode: mode ?? "normal",
      openNote,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      interruptId: run.waitingFor,
    });
}

const findRun = (runId?: string) =>
  useChatStore.getState().runs.find(({ id }) => id === runId);

export function connect() {
  const { setConnection, receive, reset } = useChatStore.getState();
  socket = openSocket({
    onReady: () => {
      setConnection("connected");
      for (const run of useChatStore.getState().runs.filter(isOpen))
        if (run.state.status === "sending") post(run);
        else resume(run);
    },
    onDrop: () => setConnection("reconnecting"),
    onMessage: (message) => {
      const run = findRun(message.runId);
      if (
        !run &&
        message.type === "event" &&
        message.event.type === "RUN_STARTED"
      )
        useChatStore.getState().add([
          {
            id: message.runId,
            threadId: message.event.threadId,
            content: [],
            mode: null,
            sentAt: new Date().toISOString(),
            state: { status: "running" },
          },
        ]);

      if (message.type === "error" && message.code === "run_ended" && run)
        resume(run);
      else receive(message);
    },
  });
  return () => {
    socket?.close();
    socket = null;
    reset();
  };
}

function start(
  run: Pick<
    Run,
    | "threadId"
    | "content"
    | "mode"
    | "openNote"
    | "answer"
    | "approval"
    | "waitingFor"
  >,
) {
  const id = crypto.randomUUID();
  useChatStore.getState().add([
    {
      ...run,
      id,
      sentAt: new Date().toISOString(),
      state: { status: "sending" },
    },
  ]);
  const added = findRun(id);
  if (added) post(added);
}

export const sendMessage = (
  threadId: string,
  content: ContentPart[],
  mode: Mode,
  openNote?: string,
  waitingFor?: string,
) => start({ threadId, content, mode, openNote, waitingFor });

export const decideApproval = (
  threadId: string,
  interruptId: string,
  decision: ApprovalDecision,
) =>
  start({
    threadId,
    content: [],
    mode: null,
    approval: { interruptId, decision },
  });

export const decidePlan = (
  threadId: string,
  interruptId: string,
  decision: PlanDecision,
) =>
  start({
    threadId,
    content: [],
    mode: null,
    answer: { interruptId, decision },
  });

export function followUnanswered(threadId: string, messages: Message[]) {
  const answered = new Set(
    messages.filter(({ role }) => role === "assistant").map((m) => m.runId),
  );
  const unanswered = messages.filter(
    ({ role, runId, scheduled }) =>
      role === "user" && !scheduled && !answered.has(runId) && !findRun(runId),
  );
  useChatStore.getState().add(
    unanswered.map(({ runId, content, createdAt }) => ({
      id: runId,
      threadId,
      content: partsOf(content),
      mode: null,
      sentAt: createdAt,
      state: { status: "running" },
    })),
  );
  for (const { runId } of unanswered) resume({ id: runId, lastEventId: 0 });
}

function act(type: "cancel" | "delete" | "send_now", runId: string) {
  useChatStore.getState().act(runId);
  send({ type, runId });
}

export const cancelRun = (runId: string) => act("cancel", runId);

export function cancelResearch(threadId: string, runId: string) {
  if (!findRun(runId))
    useChatStore.getState().add([
      {
        id: runId,
        threadId,
        content: [],
        mode: null,
        sentAt: new Date().toISOString(),
        state: { status: "running" },
      },
    ]);
  cancelRun(runId);
}

export const deleteQueued = (runId: string) => act("delete", runId);

export const sendNow = (runId: string) => act("send_now", runId);

export function editQueued(runId: string, content: ContentPart[]) {
  useChatStore.getState().edit(runId, content);
  send({ type: "edit", runId, content });
}
