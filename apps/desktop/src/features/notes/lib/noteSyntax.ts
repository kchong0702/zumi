import type { Root } from "mdast";
import { findAndReplace } from "mdast-util-find-and-replace";
import { visit } from "unist-util-visit";
import type { ListedNote } from "../api/notes";
import { noteLink } from "./notes";

const CITATION = /\[src_[0-9a-f]{12}:\d+(?:-\d+)?\]/g;
const EMBED = /!\[\[([^[\]|#]+)[^[\]]*\]\]/g;
const NOTE_LINK = /\[\[([^[\]|]+)(?:\|([^[\]]+))?\]\]/g;
const CALLOUT = /^\[!([\w-]+)\][+-]?[ \t]*(.*)\n?/;
const VIDEO_PART =
  /^<iframe src="(https:\/\/www\.youtube-nocookie\.com\/embed\/[\w-]+\?start=\d+(?:&end=\d+)?)"(?: allowfullscreen)?><\/iframe>\s*$/;

function findNote(target: string, notes: ListedNote[]) {
  const page = target
    .replace(/#.*|\.md$/g, "")
    .trim()
    .toLowerCase();
  return notes.find(({ path }) =>
    `/${path.toLowerCase()}`.endsWith(`/${page}.md`),
  );
}

export function noteSyntax({ notes }: { notes: ListedNote[] }) {
  return (tree: Root, file: unknown) => {
    const source = String(file);

    visit(tree, "inlineMath", (node, index, parent) => {
      const start = node.position?.start.offset;
      const end = node.position?.end.offset;
      if (!parent || index === undefined || end === undefined) return;
      const written = source.slice(start, end);
      if (written.startsWith("$$"))
        node.data = {
          ...node.data,
          hProperties: { className: ["language-math", "math-display"] },
        };
      else if (/^\$\s|\s\$$/.test(written) || /\d/.test(source.charAt(end)))
        parent.children[index] = { type: "text", value: written };
    });

    visit(tree, "html", (node, index, parent) => {
      const src = VIDEO_PART.exec(node.value)?.[1];
      if (src && parent && index !== undefined)
        parent.children[index] = {
          type: "paragraph",
          data: { hName: "video", hProperties: { src } },
          children: [],
        };
    });

    visit(tree, "blockquote", (node) => {
      const [first] = node.children;
      const text = first?.type === "paragraph" ? first.children[0] : undefined;
      const callout = text?.type === "text" && CALLOUT.exec(text.value);
      if (!callout) return;
      const [marker, type, title] = callout;
      text.value = text.value.slice(marker.length);
      node.data = {
        hName: "aside",
        hProperties: { dataCallout: type.toLowerCase() },
      };
      node.children.unshift({
        type: "paragraph",
        children: [
          {
            type: "strong",
            children: [{ type: "text", value: title || type }],
          },
        ],
      });
    });

    findAndReplace(tree, [
      [
        CITATION,
        (marker: string) => ({
          type: "emphasis",
          data: { hName: "cite" },
          children: [{ type: "text", value: marker }],
        }),
      ],
      [
        EMBED,
        (_embed: string, target: string) => ({
          type: "emphasis",
          data: { hName: "picture" },
          children: [{ type: "text", value: target.trim() }],
        }),
      ],
      [
        NOTE_LINK,
        (_link: string, target: string, label: string | undefined) => {
          const note = findNote(target, notes);
          const text = label ?? target;
          return note
            ? {
                type: "link",
                url: noteLink(note.path),
                children: [{ type: "text", value: text }],
              }
            : text;
        },
      ],
    ]);

    visit(tree, "paragraph", (node) => {
      if (node.children[0]?.data?.hName === "picture")
        node.data = { hName: "figure" };
    });
  };
}
