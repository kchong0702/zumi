import { create } from "zustand";

interface ConnectionState {
  inBrowser: string[];
  enterBrowser: (id: string) => void;
  leaveBrowser: (id: string) => void;
}

export const useConnectionStore = create<ConnectionState>()((set) => ({
  inBrowser: [],
  enterBrowser: (id) =>
    set(({ inBrowser }) => ({ inBrowser: [...inBrowser, id] })),
  leaveBrowser: (id) =>
    set(({ inBrowser }) => ({
      inBrowser: inBrowser.filter((waiting) => waiting !== id),
    })),
}));
