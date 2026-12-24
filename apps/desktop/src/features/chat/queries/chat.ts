import { mutationOptions, queryOptions } from "@tanstack/react-query";
import { openThread } from "../api/chat";
import type { Mode } from "../api/socket";
import type { ContentPart } from "../lib/attachments";
import { isBusy, useChatStore } from "../state/chatStore";
import { sendMessage } from "../state/connection";
import { approvalsQueryOptions } from "./approvals";

export const threadQueryOptions = (subject?: string) =>
  queryOptions({
    queryKey: ["chat", "thread", subject ?? null],
    queryFn: () => openThread(subject),
    staleTime: Infinity,
  });

export const sendMessageMutationOptions = mutationOptions({
  mutationFn: async (
    {
      content,
      mode,
      subject,
      openNote,
    }: {
      content: ContentPart[];
      mode: Mode;
      subject?: string;
      openNote?: string;
    },
    { client },
  ) => {
    const thread = await client.ensureQueryData(threadQueryOptions(subject));
    const waiting = client
      .getQueryData(approvalsQueryOptions(thread.id).queryKey)
      ?.filter(({ status, card }) => status === "waiting" && card);
    sendMessage(
      thread.id,
      content,
      subject === undefined ? mode : "normal",
      openNote,
      waiting?.length === 1 && !isBusy(useChatStore.getState().runs, thread.id)
        ? waiting[0]?.id
        : undefined,
    );
  },
});
