import "katex/dist/katex.min.css";
import { useMemo } from "react";
import type { Options } from "react-markdown";
import { Link } from "react-router";
import rehypeKatex from "rehype-katex";
import remarkMath from "remark-math";
import ExternalLink from "@/shared/components/ExternalLink";
import Markdown from "@/shared/components/Markdown";
import { useNotes } from "../hooks/useNotes";
import { NoteContext, type CitedText } from "../lib/noteContext";
import { noteSyntax } from "../lib/noteSyntax";
import CitationButton from "./CitationButton";
import Diagram from "./Diagram";
import EditedExperiment from "./EditedExperiment";
import styles from "./NoteBody.module.css";
import OutdatedClaim from "./OutdatedClaim";
import Picture from "./Picture";
import VideoPart from "./VideoPart";

const rehypePlugins: Options["rehypePlugins"] = [
  [rehypeKatex, { errorColor: "var(--err)", maxSize: 20 }],
];

const components: Options["components"] = {
  a: ({ href, children }) =>
    href?.startsWith("/notes/") ? (
      <Link to={href}>{children}</Link>
    ) : (
      <ExternalLink href={href}>{children}</ExternalLink>
    ),
  cite: ({ children }) => <CitationButton marker={String(children)} />,
  code: ({ className, children }) =>
    className === "language-mermaid" ? (
      <Diagram source={String(children)} />
    ) : (
      <code>{children}</code>
    ),
  data: ({ value }) =>
    typeof value === "string" ? <EditedExperiment name={value} /> : null,
  mark: ({ children }) => <OutdatedClaim>{children}</OutdatedClaim>,
  picture: ({ children }) => <Picture target={String(children)} />,
  video: ({ src }) =>
    typeof src === "string" ? <VideoPart src={src} /> : null,
};

export default function NoteBody({ note }: { note: CitedText }) {
  const { data: notes } = useNotes();
  const remarkPlugins = useMemo<Options["remarkPlugins"]>(
    () => [remarkMath, [noteSyntax, { notes: notes ?? [] }]],
    [notes],
  );
  return (
    <NoteContext value={note}>
      <div className={styles.body}>
        <Markdown
          skipHtml
          remarkPlugins={remarkPlugins}
          rehypePlugins={rehypePlugins}
          components={components}
        >
          {note.content.replace(/^---\n[\s\S]*?\n---\n/, "")}
        </Markdown>
      </div>
    </NoteContext>
  );
}
