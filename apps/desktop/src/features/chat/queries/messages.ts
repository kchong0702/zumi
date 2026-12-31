import { infiniteQueryOptions, type QueryClient } from "@tanstack/react-query";
import { PAGE_SIZE, fetchMessages } from "../api/chat";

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

export async function fetchLoadedPages<Card>(
  client: QueryClient,
  threadId: string,
  fetchPage: (before: string | null) => Promise<Card[]>,
) {
  const messages = client.getQueryData(messagesQueryOptions(threadId).queryKey);
  const pages = await Promise.all(
    (messages?.pageParams ?? [null]).map(fetchPage),
  );
  return pages.flat();
}
