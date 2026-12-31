import type { Message } from "../api/chat";
import { openSocket, type AppMessage, type Mode } from "../api/socket";
import { isOpen, useChatStore, type Run } from "./chatStore";

let socket: ReturnType<typeof openSocket> | null = null;

const send = (message: AppMessage) => {
  if (useChatStore.getState().connection === "connected") socket?.send(message);
};

const resume = ({ id, lastEventId }: Pick<Run, "id" | "lastEventId">) =>
  send({ type: "resume", runId: id, lastEventId });

const post = ({ id, text, threadId, mode }: Run) =>
  send({
    type: "message",
    id,
    text,
    threadId,
    mode: mode ?? "normal",
  });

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

export function sendMessage(threadId: string, text: string, mode: Mode) {
  const id = crypto.randomUUID();
  useChatStore.getState().add([
    {
      id,
      threadId,
      text,
      mode,
      sentAt: new Date().toISOString(),
      state: { status: "sending" },
    },
  ]);
  const run = findRun(id);
  if (run) post(run);
}

export function followUnanswered(threadId: string, messages: Message[]) {
  const answered = new Set(
    messages.filter(({ role }) => role === "assistant").map((m) => m.runId),
  );
  const unanswered = messages.filter(
    ({ role, runId }) =>
      role === "user" && !answered.has(runId) && !findRun(runId),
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

export const deleteQueued = (runId: string) => act("delete", runId);

export const sendNow = (runId: string) => act("send_now", runId);

export function editQueued(runId: string, content: ContentPart[]) {
  useChatStore.getState().edit(runId, content);
  send({ type: "edit", runId, content });
}
