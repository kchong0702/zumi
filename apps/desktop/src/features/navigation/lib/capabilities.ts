import {
  BookOpen,
  CalendarClock,
  Layers,
  MessageSquare,
  type LucideIcon,
} from "lucide-react";

export type CapabilityKey = "chat" | "schedule" | "research" | "marketplace";

export type Category = "core" | "knowledge";

export interface Capability {
  key: CapabilityKey;
  category: Category;
  path: string;
  icon: LucideIcon;
}

export const capabilities: Capability[] = [
  { key: "chat", category: "core", path: "/chat", icon: MessageSquare },
  { key: "schedule", category: "core", path: "/schedule", icon: CalendarClock },
  {
    key: "research",
    category: "knowledge",
    path: "/research",
    icon: BookOpen,
  },
  { key: "marketplace", category: "core", path: "/marketplace", icon: Layers },
];

export function capabilityAt(pathname: string): Capability | undefined {
  return capabilities.find(({ path }) => pathname.startsWith(path));
}
