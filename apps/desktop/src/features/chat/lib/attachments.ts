export type FilePart = {
  type: "image" | "audio" | "video" | "document";
  source: { type: "file"; value: string; provider: "zumi"; mimeType: string };
  metadata: { filename: string };
};

export type ContentPart = { type: "text"; text: string } | FilePart;

export const filePart = (
  filename: string,
  sha256: string,
  mimeType: string,
): FilePart => ({
  type: mimeType.startsWith("image/") ? "image" : "document",
  source: { type: "file", value: sha256, provider: "zumi", mimeType },
  metadata: { filename },
});

export const contentOf = (text: string, files: FilePart[]): ContentPart[] =>
  text ? [{ type: "text", text }, ...files] : files;

export const partsOf = (content: string | ContentPart[]) =>
  typeof content === "string" ? contentOf(content, []) : content;

export const textOf = (content: string | ContentPart[]) =>
  partsOf(content)
    .flatMap((part) => (part.type === "text" ? [part.text] : []))
    .join("\n\n");

export const filesOf = (content: ContentPart[]) =>
  content.filter((part): part is FilePart => part.type !== "text");

export const withFileNames = (content: string) =>
  content.replace(/!?\[([^\]\n]*)\]\(asset:[0-9a-f]{64}\)/g, "$1");
