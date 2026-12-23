import { create } from "zustand";

interface ConnectionState {
  inBrowser: string | null;
  enterBrowser: (id: string) => void;
  leaveBrowser: (id: string) => void;
}

export const useConnectionStore = create<ConnectionState>()((set) => ({
  inBrowser: null,
  enterBrowser: (id) => set({ inBrowser: id }),
  leaveBrowser: (id) =>
    set(({ inBrowser }) => (inBrowser === id ? { inBrowser: null } : {})),
}));
