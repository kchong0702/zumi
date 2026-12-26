import { mutationOptions, queryOptions } from "@tanstack/react-query";
import { fetchAlwaysAllowed, stopAlwaysAllowing } from "../api/alwaysAllowed";

export const alwaysAllowedQueryOptions = queryOptions({
  queryKey: ["always-allowed"],
  queryFn: ({ signal }) => fetchAlwaysAllowed(signal),
  staleTime: 0,
});

export const stopAlwaysAllowingMutationOptions = mutationOptions({
  mutationFn: stopAlwaysAllowing,
  onSuccess: (left, _tool, _result, { client }) =>
    client.setQueryData(alwaysAllowedQueryOptions.queryKey, left),
});
