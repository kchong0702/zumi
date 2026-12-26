import type { Kind, MarketplaceItem } from "@/features/marketplace";

export interface Capability {
  id: string;
  kind: "core" | Kind;
  name: string;
  description: string;
  whenOff: string;
  path?: string;
  on: boolean;
  saveFailed: boolean;
}

export const CORE = [{ id: "research", path: "/research" }] as const;

export const isInstalled = ({ status }: MarketplaceItem) =>
  status === "active" ||
  status === "update_available" ||
  status === "reconnect_needed";
