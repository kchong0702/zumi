import { createContext } from "react";
import type { Citation, Source, Visual } from "../api/notes";

export interface CitedText {
  content: string;
  citations: (Omit<Citation, "quote"> & { quote?: string | null })[];
  sources: Pick<Source, "id" | "title" | "address" | "fileId">[];
  visuals: Visual[];
}

export const NoteContext = createContext<CitedText | null>(null);
