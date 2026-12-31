import { mutationOptions, queryOptions } from "@tanstack/react-query";
import { openThread } from "../api/chat";
import type { Mode } from "../api/socket";
import { sendMessage } from "../state/connection";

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
    sendMessage(
      thread.id,
      content,
      subject === undefined ? mode : "normal",
      openNote,
    );
  },
});
