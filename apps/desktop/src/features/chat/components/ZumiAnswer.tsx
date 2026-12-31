import Markdown from "@/shared/components/Markdown";

export default function ZumiAnswer({ children }: { children: string }) {
  return (
    <Markdown>
      {children.replace(/(?<=[\d\u2069])\s*\[run_\d+:\w+\]/g, "")}
    </Markdown>
  );
}
