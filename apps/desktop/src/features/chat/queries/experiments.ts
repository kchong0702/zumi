import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { fetchExperiments } from "../api/experiments";
import { fetchLoadedPages } from "./messages";

export const experimentsQueryOptions = (threadId: string) =>
  queryOptions({
    queryKey: ["experiments", threadId],
    queryFn: ({ client, signal }) =>
      fetchLoadedPages(client, threadId, (before) =>
        fetchExperiments(threadId, before, signal),
      ),
    refetchOnWindowFocus: "always",
  });

export const reloadExperiments = (client: QueryClient) =>
  client.invalidateQueries({ queryKey: ["experiments"] });
