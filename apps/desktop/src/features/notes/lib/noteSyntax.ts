import type { Link, PhrasingContent, Root } from "mdast";
import { findAndReplace } from "mdast-util-find-and-replace";
import { visit } from "unist-util-visit";
import type { ListedNote } from "@/shared/api/notes";
import { noteLink } from "@/shared/lib/wikiPath";

export const CITATION = /\[src_[0-9a-f]{12}:\d+(?:-\d+)?\]/g;
const EMBED = /!\[\[([^[\]|#]+)[^[\]]*\]\]/g;
const NOTE_LINK = /\[\[([^[\]|]+)(?:\|([^[\]]+))?\]\]/g;
const CALLOUT = /^\[!([\w-]+)\][+-]?[ \t]*/;
const OUTDATED = "==[outdated] ";
const RUN = /^run_\w+ · |\s*\[run_\w+:[^\]]+\]/g;
const EXPERIMENT = /^<!-- experiment ([a-z0-9-]+) -->/;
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

const linkTo = ({ path }: ListedNote, text: string): Link => ({
  type: "link",
  url: noteLink(path),
  children: [{ type: "text", value: text }],
});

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
      const experiment = EXPERIMENT.exec(node.value)?.[1];
      if (experiment && parent && index !== undefined)
        parent.children[index] = {
          type: "paragraph",
          data: { hName: "data", hProperties: { value: experiment } },
          children: [],
        };
    });

    visit(tree, "blockquote", (node) => {
      const [first] = node.children;
      if (first?.type !== "paragraph") return;
      const { children } = first;
      const [text] = children;
      const callout = text?.type === "text" && CALLOUT.exec(text.value);
      if (!callout) return;
      const [marker, type] = callout;
      text.value = text.value.slice(marker.length);
      if (text.value.startsWith("\n") || (!text.value && !children[1]))
        text.value = type + text.value;
      const lineEnd = children.findIndex(
        (child) => child.type === "text" && child.value.includes("\n"),
      );
      const last = children[lineEnd];
      const title = children.splice(0, last ? lineEnd : children.length);
      if (last?.type === "text") {
        const [line, ...rest] = last.value.split("\n");
        title.push({ type: "text", value: line ?? "" });
        last.value = rest.join("\n");
      } else node.children.shift();
      node.data = {
        hName: "aside",
        hProperties: { dataCallout: type.toLowerCase() },
      };
      node.children.unshift({
        type: "paragraph",
        children: [{ type: "strong", children: title }],
      });
    });

    visit(tree, "text", (node, index, parent) => {
      const start = node.value.indexOf(OUTDATED);
      if (start < 0 || !parent || index === undefined) return;
      const claim = node.value.slice(start + OUTDATED.length);
      const end = parent.children.findIndex(
        (child, at) =>
          at >= index &&
          child.type === "text" &&
          (child === node ? claim : child.value).includes("=="),
      );
      const last = parent.children[end];
      if (last?.type !== "text") return;
      const before = node.value.slice(0, start);
      node.value = claim;
      const close = last.value.indexOf("==");
      const after = last.value.slice(close + 2);
      last.value = last.value.slice(0, close);
      parent.children.splice(
        index,
        end - index + 1,
        { type: "text", value: before },
        {
          type: "emphasis",
          data: { hName: "mark" },
          children: parent.children.slice(index, end + 1) as PhrasingContent[],
        },
        { type: "text", value: after },
      );
    });

    findAndReplace(tree, [
      [
        new RegExp(`${CITATION.source}[.,;:!?)]*`, "g"),
        (cited: string) => {
          const end = cited.indexOf("]") + 1;
          return {
            type: "emphasis",
            data: {
              hName: "span",
              hProperties: { style: "white-space: nowrap" },
            },
            children: [
              {
                type: "emphasis",
                data: { hName: "cite" },
                children: [{ type: "text", value: cited.slice(0, end) }],
              },
              { type: "text", value: cited.slice(end) },
            ],
          };
        },
      ],
      [
        EMBED,
        (_embed: string, target: string) => {
          const note = findNote(target, notes);
          return note
            ? linkTo(note, note.title)
            : {
                type: "emphasis",
                data: { hName: "picture" },
                children: [{ type: "text", value: target.trim() }],
              };
        },
      ],
      [
        NOTE_LINK,
        (_link: string, target: string, label: string | undefined) => {
          const note = findNote(target, notes);
          const text = label ?? target;
          return note ? linkTo(note, text) : text;
        },
      ],
      [RUN, ""],
    ]);

    visit(tree, "paragraph", (node) => {
      if (node.children[0]?.data?.hName === "picture")
        node.data = { hName: "figure" };
    });
  };
}
