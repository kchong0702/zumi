import {
  infiniteQueryOptions,
  mutationOptions,
  queryOptions,
} from "@tanstack/react-query";
import { PAGE_SIZE, fetchMessages, openThread } from "../api/chat";
import type { Mode } from "../api/socket";
import { sendMessage } from "../state/connection";

export const threadQueryOptions = (subject?: string) =>
  queryOptions({
    queryKey: ["chat", "thread", subject ?? null],
    queryFn: () => openThread(subject),
    staleTime: Infinity,
  });

export const messagesQueryOptions = (threadId: string) =>
  infiniteQueryOptions({
    queryKey: ["chat", threadId, "messages"],
    queryFn: ({ pageParam, signal }) =>
      fetchMessages(threadId, pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) =>
      page.length === PAGE_SIZE ? page[0]?.createdAt : undefined,
    gcTime: Infinity,
    refetchOnWindowFocus: "always",
    refetchInterval: 30_000,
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
