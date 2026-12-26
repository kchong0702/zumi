import {
  mutationOptions,
  queryOptions,
  type QueryClient,
} from "@tanstack/react-query";
import {
  changeSchedule,
  deleteSchedule,
  fetchSchedules,
} from "../api/schedules";

export const schedulesQueryOptions = queryOptions({
  queryKey: ["schedules"],
  queryFn: ({ signal }) => fetchSchedules(signal),
  staleTime: 0,
  refetchOnWindowFocus: "always",
  refetchInterval: 5_000,
});

const reloadSchedules = (client: QueryClient) =>
  client.invalidateQueries({ queryKey: schedulesQueryOptions.queryKey });

export const changeScheduleMutationOptions = mutationOptions({
  mutationFn: changeSchedule,
  onSettled: (_data, _error, _change, _result, { client }) =>
    reloadSchedules(client),
});

export const deleteScheduleMutationOptions = mutationOptions({
  mutationFn: deleteSchedule,
  onSettled: (_data, _error, _id, _result, { client }) =>
    reloadSchedules(client),
});
