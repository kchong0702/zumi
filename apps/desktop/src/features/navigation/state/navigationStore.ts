import { create } from "zustand";

type NavigationDialog = "capabilities" | "commands";

interface NavigationState {
  dialog: NavigationDialog | null;
  open: (dialog: NavigationDialog) => void;
  close: () => void;
}

export const useNavigationStore = create<NavigationState>()((set) => ({
  dialog: null,
  open: (dialog) => set({ dialog }),
  close: () => set({ dialog: null }),
}));
