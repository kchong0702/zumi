import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { notesQueryOptions } from "@/shared/api/notes";
import {
  addToNoteMutationOptions,
  experimentsQueryOptions,
  reloadExperiments,
  undoAddToNoteMutationOptions,
} from "../queries/experiments";
import { isOpen, type Run } from "../state/chatStore";

export function useExperiments(threadId: string | undefined, runs: Run[]) {
  const queryClient = useQueryClient();
  const changes = runs.flatMap((run) => {
    const steps = run.parts.filter(
      (part) =>
        part.kind === "step" &&
        part.done &&
        (part.name === "declare_experiment" || part.name === "run_experiment"),
    );
    return steps.length && !isOpen(run) ? [...steps, run] : steps;
  }).length;

  useEffect(() => {
    if (changes) void reloadExperiments(queryClient);
  }, [queryClient, changes]);

  return useQuery({
    ...experimentsQueryOptions(threadId ?? ""),
    enabled: threadId !== undefined,
  });
}

export function useNotes() {
  return useQuery(notesQueryOptions);
}

export function useAddedTo(name: string, run: string | null) {
  const { data: notes = [] } = useNotes();
  return notes
    .filter(({ experiments }) =>
      experiments.some((added) => added.name === name && added.run === run),
    )
    .map(({ path, subject, title }) => ({
      note: path,
      title: [subject, title].filter(Boolean).join(" / "),
    }));
}

export function useAddToNote() {
  return useMutation(addToNoteMutationOptions);
}

export function useUndoAddToNote() {
  return useMutation(undoAddToNoteMutationOptions);
}
