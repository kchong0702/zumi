import Markdown from "@/shared/components/Markdown";

export default function ZumiAnswer({ children }: { children: string }) {
  return <Markdown>{children.replace(/\s*\[run_\d+:\w+\]/g, "")}</Markdown>;
}
