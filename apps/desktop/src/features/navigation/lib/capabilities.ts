import { MessageSquare, type LucideIcon } from "lucide-react";

export type CapabilityKey = "chat";

export type Category = "core";

export interface Capability {
  key: CapabilityKey;
  category: Category;
  path: string;
  icon: LucideIcon;
}

export const capabilities: Capability[] = [
  { key: "chat", category: "core", path: "/chat", icon: MessageSquare },
];

export function capabilityAt(pathname: string): Capability | undefined {
  return capabilities.find(({ path }) => pathname.startsWith(path));
}
