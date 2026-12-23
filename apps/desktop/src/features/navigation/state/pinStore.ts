import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { CapabilityKey } from "../lib/capabilities";

interface PinState {
  pinned: CapabilityKey[];
  togglePin: (key: CapabilityKey) => void;
}

export const usePinStore = create<PinState>()(
  persist(
    (set) => ({
      pinned: ["chat", "schedule", "research", "marketplace"],
      togglePin: (key) =>
        set(({ pinned }) => ({
          pinned: pinned.includes(key)
            ? pinned.filter((other) => other !== key)
            : [...pinned, key],
        })),
    }),
    { name: "zumi:pins" },
  ),
);
