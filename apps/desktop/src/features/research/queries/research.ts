import { queryOptions } from "@tanstack/react-query";
import { fetchDeepResearch } from "../api/research";

export const deepResearchQueryOptions = queryOptions({
  queryKey: ["research", "deep"],
  queryFn: ({ signal }) => fetchDeepResearch(signal),
  refetchInterval: 5_000,
});
