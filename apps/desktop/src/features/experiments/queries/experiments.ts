import {
  mutationOptions,
  queryOptions,
  type QueryClient,
} from "@tanstack/react-query";
import { HttpError } from "@/shared/api/http";
import { notesQueryOptions } from "@/shared/api/notes";
import { currentSession, userIdOf } from "@/shared/api/session";
import {
  addToNote,
  fetchExperiment,
  fetchFiles,
  runExperiment,
  saveFile,
  undoAddToNote,
} from "../api/experiments";
import { draftsKey, useDraftStore } from "../state/draftStore";

export const experimentQueryOptions = (name: string) =>
  queryOptions({
    queryKey: ["experiment", name],
    queryFn: ({ signal }) => fetchExperiment(name, signal),
  });

export const filesQueryOptions = (name: string) =>
  queryOptions({
    queryKey: ["experimentFiles", name],
    queryFn: ({ signal }) => fetchFiles(name, signal),
    staleTime: 0,
    refetchOnWindowFocus: true,
  });

async function saveDraft(
  client: QueryClient,
  userId: string | undefined,
  name: string,
  path: string,
) {
  const key = draftsKey(userId, name);
  const draftOf = () => useDraftStore.getState().experiments[key]?.[path];
  const { setDraft } = useDraftStore.getState();
  const draft = draftOf();
  if (!draft || draft.problem === "changed") return;
  const { queryKey } = filesQueryOptions(name);
  let sha: string;
  try {
    if (userIdOf(await currentSession()) !== userId)
      throw new Error("Another user signed in");
    ({ sha } = await saveFile(name, path, {
      content: draft.text,
      sha: draft.sha,
    }));
  } catch (error) {
    const files =
      error instanceof HttpError && [404, 409].includes(error.status)
        ? await client
            .fetchQuery(filesQueryOptions(name))
            .catch(() => undefined)
        : undefined;
    const newest = files?.find((file) => file.path === path);
    const current = draftOf() ?? draft;
    if (newest?.content !== draft.text) {
      setDraft(key, path, {
        ...current,
        problem: newest ? "changed" : files ? "deleted" : "failed",
      });
      return;
    }
    ({ sha } = newest);
  }
  await client.cancelQueries({ queryKey });
  client.setQueryData(queryKey, (files) =>
    files?.map((file) =>
      file.path === path ? { ...file, sha, content: draft.text } : file,
    ),
  );
  const experimentKey = experimentQueryOptions(name).queryKey;
  client.setQueryData(
    experimentKey,
    (experiment) =>
      experiment && {
        ...experiment,
        edited: true,
        editedFiles: [...new Set([...experiment.editedFiles, path])],
      },
  );
  if (client.isFetching({ queryKey: experimentKey }))
    void client.invalidateQueries({ queryKey: experimentKey });
  const { text = draft.text } = draftOf() ?? {};
  setDraft(key, path, text === draft.text ? null : { text, sha });
}

export const saveDraftsMutationOptions = (
  userId: string | undefined,
  name: string,
) =>
  mutationOptions({
    scope: { id: `drafts:${draftsKey(userId, name)}` },
    mutationFn: async (_: void, { client }) => {
      const drafts = () =>
        useDraftStore.getState().experiments[draftsKey(userId, name)] ?? {};
      for (const path of Object.keys(drafts()))
        await saveDraft(client, userId, name, path);
      return Object.values(drafts()).every(({ problem }) => !problem);
    },
  });

const reloadNotes = (client: QueryClient) =>
  Promise.all(
    [["experiment"], ["note"], notesQueryOptions.queryKey].map((queryKey) =>
      client.invalidateQueries({ queryKey }),
    ),
  );

export const runExperimentMutationOptions = mutationOptions({
  mutationFn: runExperiment,
  onSettled: (_data, _error, _run, _result, { client }) => reloadNotes(client),
});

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
