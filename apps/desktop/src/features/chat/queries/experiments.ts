import {
  mutationOptions,
  queryOptions,
  type QueryClient,
} from "@tanstack/react-query";
import { notesQueryOptions } from "@/shared/api/notes";
import { addToNote, fetchExperiments, undoAddToNote } from "../api/experiments";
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

const reloadNotes = (client: QueryClient) =>
  Promise.all([
    client.invalidateQueries({ queryKey: ["note"] }),
    client.invalidateQueries({ queryKey: notesQueryOptions.queryKey }),
  ]);

export const addToNoteMutationOptions = mutationOptions({
  mutationFn: addToNote,
  onSettled: (_data, _error, _added, _result, { client }) =>
    reloadNotes(client),
});

export const undoAddToNoteMutationOptions = mutationOptions({
  mutationFn: undoAddToNote,
  onSettled: (_data, _error, _undone, _result, { client }) =>
    reloadNotes(client),
});
