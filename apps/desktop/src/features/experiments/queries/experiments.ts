import {
  mutationOptions,
  queryOptions,
  type QueryClient,
} from "@tanstack/react-query";
import { HttpError } from "@/shared/api/http";
import { notesQueryOptions } from "@/shared/api/notes";
import {
  addToNote,
  fetchExperiment,
  fetchFiles,
  runExperiment,
  saveFile,
  undoAddToNote,
} from "../api/experiments";
import { useDraftStore } from "../state/draftStore";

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

async function saveDraft(client: QueryClient, name: string, path: string) {
  const draftOf = () => useDraftStore.getState().experiments[name]?.[path];
  const { setDraft } = useDraftStore.getState();
  const draft = draftOf();
  if (!draft || draft.problem === "changed") return;
  const { queryKey } = filesQueryOptions(name);
  let sha: string;
  try {
    ({ sha } = await saveFile(name, path, {
      content: draft.text,
      sha: draft.sha,
    }));
  } catch (error) {
    const files =
      error instanceof HttpError && error.status === 409
        ? await client
            .fetchQuery(filesQueryOptions(name))
            .catch(() => undefined)
        : undefined;
    const newest = files?.find((file) => file.path === path);
    const current = draftOf() ?? draft;
    if (newest?.content !== draft.text) {
      setDraft(name, path, {
        ...current,
        problem: newest ? "changed" : "failed",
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
  client.setQueryData(
    experimentQueryOptions(name).queryKey,
    (experiment) =>
      experiment && {
        ...experiment,
        edited: true,
        editedFiles: [...new Set([...experiment.editedFiles, path])],
      },
  );
  const { text = draft.text } = draftOf() ?? {};
  setDraft(name, path, text === draft.text ? null : { text, sha });
}

export const saveDraftsMutationOptions = (name: string) =>
  mutationOptions({
    scope: { id: `drafts:${name}` },
    mutationFn: async (_: void, { client }) => {
      const drafts = () => useDraftStore.getState().experiments[name] ?? {};
      for (const path of Object.keys(drafts()))
        await saveDraft(client, name, path);
      return Object.keys(drafts()).length === 0;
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
