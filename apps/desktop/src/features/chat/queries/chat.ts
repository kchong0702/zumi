import {
  infiniteQueryOptions,
  mutationOptions,
  queryOptions,
} from "@tanstack/react-query";
import { PAGE_SIZE, fetchMessages, openGeneralThread } from "../api/chat";
import type { Mode } from "../api/socket";
import { sendMessage } from "../state/connection";

export const generalThreadQueryOptions = queryOptions({
  queryKey: ["chat", "general"],
  queryFn: openGeneralThread,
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
    { text, mode }: { text: string; mode: Mode },
    { client },
  ) => {
    const thread = await client.ensureQueryData(generalThreadQueryOptions);
    sendMessage(thread.id, text, mode);
  },
});
