import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { notesQueryOptions } from "@/shared/api/notes";
import { sessionQueryOptions, userIdOf } from "@/shared/api/session";
import {
  addToNoteMutationOptions,
  experimentQueryOptions,
  filesQueryOptions,
  runExperimentMutationOptions,
  saveDraftsMutationOptions,
  undoAddToNoteMutationOptions,
} from "../queries/experiments";
import { type Draft, draftsKey, useDraftStore } from "../state/draftStore";

const SAVE_AFTER_MS = 1_000;
const MAX_OUTPUT_LENGTH = 20_000;

export function useExperiment(name: string) {
  return useQuery(experimentQueryOptions(name));
}

export function useExperimentFiles(name: string) {
  return useQuery(filesQueryOptions(name));
}

export function useDrafts(name: string) {
  const { data: session } = useQuery(sessionQueryOptions);
  const userId = session ? userIdOf(session) : undefined;
  const key = draftsKey(userId, name);
  const drafts = useDraftStore((state) => state.experiments[key]);
  const setDraft = useDraftStore((state) => state.setDraft);
  const save = useMutation(saveDraftsMutationOptions(userId, name));
  const { mutate } = save;

  useEffect(() => {
    if (!drafts || Object.values(drafts).every(({ problem }) => problem))
      return;
    const timer = setTimeout(mutate, SAVE_AFTER_MS);
    return () => clearTimeout(timer);
  }, [drafts, mutate]);

  useEffect(() => {
    mutate();
    return () => mutate();
  }, [mutate]);

  return {
    drafts: drafts ?? {},
    setDraft: (path: string, draft: Draft | null) => setDraft(key, path, draft),
    save,
  };
}

export function useRunExperiment(name: string) {
  const [output, setOutput] = useState("");
  const running = useRef<AbortController | null>(null);
  const run = useMutation(runExperimentMutationOptions);

  useEffect(() => () => running.current?.abort(), []);

  async function start(save: () => Promise<boolean>) {
    running.current = new AbortController();
    const { signal } = running.current;
    if (!(await save()) || signal.aborted) return;
    setOutput("");
    run.mutate({
      name,
      signal,
      onOutput: (chunk) =>
        setOutput((printed) => (printed + chunk).slice(-MAX_OUTPUT_LENGTH)),
    });
  }

  return { ...run, output, start };
}

export function useNotes() {
  return useQuery(notesQueryOptions);
}

export function useAddedTo(name: string, run?: string | null) {
  const { data: notes = [] } = useNotes();
  return notes.flatMap(({ path, subject, title, experiments }) =>
    experiments
      .filter(
        (added) =>
          added.name === name && (run === undefined || added.run === run),
      )
      .map((added) => ({
        note: path,
        title: [subject, title].filter(Boolean).join(" / "),
        run: added.run,
      })),
  );
}

export function useAddToNote() {
  return useMutation(addToNoteMutationOptions);
}

export function useUndoAddToNote() {
  return useMutation(undoAddToNoteMutationOptions);
}
