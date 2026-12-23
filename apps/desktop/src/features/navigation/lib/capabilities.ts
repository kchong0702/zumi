import { BookOpen, MessageSquare, type LucideIcon } from "lucide-react";

export type CapabilityKey = "chat" | "research";

export type Category = "core" | "knowledge";

export interface Capability {
  key: CapabilityKey;
  category: Category;
  path: string;
  icon: LucideIcon;
}

export const capabilities: Capability[] = [
  { key: "chat", category: "core", path: "/chat", icon: MessageSquare },
  {
    key: "research",
    category: "knowledge",
    path: "/research",
    icon: BookOpen,
  },
];

export function capabilityAt(pathname: string): Capability | undefined {
  return capabilities.find(({ path }) => pathname.startsWith(path));
}
