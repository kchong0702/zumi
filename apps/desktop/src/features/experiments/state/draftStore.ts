import { create } from "zustand";
import { persist } from "zustand/middleware";

export interface Draft {
  text: string;
  sha: string;
  problem?: "failed" | "changed" | "deleted";
}

type Drafts = Record<string, Draft>;

export const draftsKey = (userId: string | undefined, name: string) =>
  `${userId}/${name}`;

interface DraftState {
  experiments: Record<string, Drafts>;
  setDraft: (key: string, path: string, draft: Draft | null) => void;
}

export const useDraftStore = create<DraftState>()(
  persist(
    (set) => ({
      experiments: {},
      setDraft: (key, path, draft) =>
        set(({ experiments }) => {
          const { [path]: _, ...others } = experiments[key] ?? {};
          return {
            experiments: {
              ...experiments,
              [key]: draft ? { ...others, [path]: draft } : others,
            },
          };
        }),
    }),
    { name: "zumi:drafts" },
  ),
);
