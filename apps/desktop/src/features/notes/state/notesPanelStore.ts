import { create } from "zustand";

interface NotesPanelState {
  open: boolean;
  setOpen: (open: boolean) => void;
}

export const useNotesPanelStore = create<NotesPanelState>()((set) => ({
  open: false,
  setOpen: (open) => set({ open }),
}));
