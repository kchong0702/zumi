import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import {
  experimentsQueryOptions,
  reloadExperiments,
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
