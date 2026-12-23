import { createContext } from "react";
import type { Note } from "../api/notes";

export const NoteContext = createContext<Note | null>(null);
