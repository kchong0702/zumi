import type { CitedText } from "./noteContext";
import { CITATION } from "./noteSyntax";

const SOURCE_LIST =
  /\r?\n\r?\nSources, as fetched:((?:\r?\n- src_[0-9a-f]{12}: [^\n]*)+)\s*$/;
const LISTED = /^- (src_[0-9a-f]{12}): (.*), (\S+), read [\d-]+ [\d:]+ UTC$/gm;

export function citedAnswer(answer: string, note: CitedText | null): CitedText {
  const list = SOURCE_LIST.exec(answer);
  const content = answer.slice(0, list?.index);
  const listed = [...(list?.[1] ?? "").matchAll(LISTED)].map(
    ([, id = "", title = "", address = ""]) => ({
      id,
      title: title === "untitled" ? null : title,
      address,
      fileId: null,
    }),
  );
  return {
    content,
    citations: [...new Set(content.match(CITATION))].map(
      (marker) =>
        note?.citations.find((cited) => cited.marker === marker) ?? {
          marker,
          sourceId: marker.slice(1, marker.indexOf(":")),
          machineRead: false,
        },
    ),
    sources: [...(note?.sources ?? []), ...listed],
    visuals: note?.visuals ?? [],
  };
}
