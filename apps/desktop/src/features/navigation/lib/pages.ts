import {
  BookOpen,
  CalendarClock,
  ChartColumn,
  Layers,
  MessageSquare,
  type LucideIcon,
} from "lucide-react";

interface Page {
  key: "chat" | "schedule" | "research" | "marketplace" | "usage";
  path: string;
  icon: LucideIcon;
}

export const pages: Page[] = [
  { key: "chat", path: "/chat", icon: MessageSquare },
  { key: "schedule", path: "/schedule", icon: CalendarClock },
  { key: "research", path: "/research", icon: BookOpen },
  { key: "marketplace", path: "/marketplace", icon: Layers },
  { key: "usage", path: "/usage", icon: ChartColumn },
];

export function pageAt(pathname: string): Page | undefined {
  return pages.find(({ path }) => pathname.startsWith(path));
}
