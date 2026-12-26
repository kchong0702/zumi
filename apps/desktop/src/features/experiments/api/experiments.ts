import { EventSourceParserStream } from "eventsource-parser/stream";
import { http, HttpError } from "@/shared/api/http";
import { wikiPath } from "@/shared/lib/wikiPath";

export interface ExperimentRun {
  run: string;
  claim: string;
  verdict: "supported" | "refuted" | "failed";
  result: Record<string, string>;
  startedBy: "agent" | "user";
  startedAt: string;
  durationMs: number;
  exitCode: number;
  changedFiles: string[];
}

export interface ExperimentDetails {
  runs: ExperimentRun[];
  scriptPath: string;
  output: string;
  edited: boolean;
  editedFiles: string[];
}

export interface ExperimentFile {
  path: string;
  sha: string;
  content: string | null;
}

export type RunFailure =
  | "not_run"
  | "result_edited"
  | "wiki_unavailable"
  | "lost";

export class RunFailedError extends Error {
  constructor(readonly code: RunFailure) {
    super(`The run ended with ${code}`);
  }
}

export const fetchExperiment = (name: string, signal: AbortSignal) =>
  http.get<ExperimentDetails>(`/api/experiments/${name}`, signal);

export const fetchFiles = (name: string, signal: AbortSignal) =>
  http
    .get<ExperimentFile[]>(`/api/experiments/${name}/files`, signal)
    .catch((error: unknown) => {
      if (error instanceof HttpError && error.status === 404) return [];
      throw error;
    });

export const saveFile = (
  name: string,
  path: string,
  edited: { content: string; sha: string },
) =>
  http.put<{ sha: string }>(
    `/api/experiments/${name}/files/${wikiPath(path)}`,
    edited,
  );

export async function runExperiment({
  name,
  signal,
  onOutput,
}: {
  name: string;
  signal: AbortSignal;
  onOutput: (output: string) => void;
}) {
  const body = await http.stream(`/api/experiments/${name}/runs`, signal);
  const events = body
    .pipeThrough(new TextDecoderStream())
    .pipeThrough(new EventSourceParserStream())
    .getReader();
  for (;;) {
    const { done, value } = await events.read().catch(() => {
      throw new RunFailedError("lost");
    });
    if (done) throw new RunFailedError("lost");
    if (value.event === "finished") return;
    const data = JSON.parse(value.data);
    if (value.event === "output") onOutput(data.output);
    if (value.event === "failed") throw new RunFailedError(data.code);
  }
}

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
