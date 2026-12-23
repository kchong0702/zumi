import { http } from "@/shared/api/http";
import { pageQuery } from "./chat";

export interface Experiment {
  runId: string;
  name: string;
  claim: string;
  prediction: {
    metric: string;
    operator: ">" | ">=" | "<" | "<=";
    threshold: string;
  };
  run: string | null;
  verdict: "supported" | "refuted" | "failed" | null;
  result: Record<string, string>;
  durationMs: number | null;
  codePath: string | null;
}

export const fetchExperiments = (
  threadId: string,
  before: string | null,
  signal: AbortSignal,
) =>
  http.get<Experiment[]>(
    `/api/experiments?threadId=${threadId}&${pageQuery(before)}`,
    signal,
  );

export const addToNote = ({
  name,
  ...added
}: {
  name: string;
  run: string;
  note: string;
}) => http.post(`/api/experiments/${name}/note`, added);

export const undoAddToNote = ({
  name,
  run,
  note,
}: {
  name: string;
  run: string;
  note: string;
}) =>
  http.delete(
    `/api/experiments/${name}/note?run=${run}&note=${encodeURIComponent(note)}`,
  );
