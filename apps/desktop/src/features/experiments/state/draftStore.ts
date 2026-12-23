import { create } from "zustand";
import { persist } from "zustand/middleware";

export interface Draft {
  text: string;
  sha: string;
  problem?: "failed" | "changed";
}

type Drafts = Record<string, Draft>;

interface DraftState {
  experiments: Record<string, Drafts>;
  setDraft: (name: string, path: string, draft: Draft | null) => void;
}

export const useDraftStore = create<DraftState>()(
  persist(
    (set) => ({
      experiments: {},
      setDraft: (name, path, draft) =>
        set(({ experiments }) => {
          const { [path]: _, ...others } = experiments[name] ?? {};
          return {
            experiments: {
              ...experiments,
              [name]: draft ? { ...others, [path]: draft } : others,
            },
          };
        }),
    }),
    { name: "zumi:drafts" },
  ),
);
