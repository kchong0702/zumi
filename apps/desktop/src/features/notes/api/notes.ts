import { invoke } from "@tauri-apps/api/core";
import { http } from "@/shared/api/http";
import type { ListedNote } from "@/shared/api/notes";
import { wikiPath } from "@/shared/lib/wikiPath";

export interface Citation {
  marker: string;
  sourceId: string;
  quote: string | null;
  machineRead: boolean;
}

export interface Source {
  id: string;
  kind: "page" | "pdf" | "word" | "transcript" | "code" | "snippet" | "image";
  title: string | null;
  address: string;
  author: string | null;
  licence: string | null;
  foundBy: "user" | "agent";
  fetchedAt: string;
  checkedAt: string | null;
  fileId: string | null;
}

export interface Visual {
  target: string;
  path: string;
  sourceId: string | null;
}

export interface Note extends ListedNote {
  content: string;
  citations: Citation[];
  sources: Source[];
  visuals: Visual[];
}

export const fetchNote = (path: string, signal: AbortSignal) =>
  http.get<Note>(`/api/wiki/notes/${wikiPath(path)}`, signal);

export const fetchFile = (path: string, signal: AbortSignal) =>
  http.file(`/api/wiki/files/${wikiPath(path)}`, signal);

export async function openSavedCopy(fileId: string) {
  const url = await http.redirect(`/api/sources/${fileId}`);
  await invoke("plugin:opener|open_url", { url });
}
