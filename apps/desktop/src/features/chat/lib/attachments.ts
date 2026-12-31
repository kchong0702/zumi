export type Attachment = { name: string; sha256: string };

const ATTACHMENT = /\[([^\]\n]*)\]\(asset:([0-9a-f]{64})\)/g;
const ATTACHED = /(?:^|\n\n)((?:\[[^\]\n]*\]\(asset:[0-9a-f]{64}\)(?:\n|$))+)$/;

export const filePart = (
  filename: string,
  sha256: string,
  mimeType: string,
): FilePart => ({
  type: mimeType.startsWith("image/") ? "image" : "document",
  source: { type: "file", value: sha256, provider: "zumi", mimeType },
  metadata: { filename },
});

export const withAttachments = (text: string, attachments: Attachment[]) =>
  [
    text,
    attachments
      .map(({ name, sha256 }) => `[${name}](asset:${sha256})`)
      .join("\n"),
  ]
    .filter(Boolean)
    .join("\n\n");

export function splitAttachments(content: string) {
  const attached = ATTACHED.exec(content);
  return {
    text: attached ? content.slice(0, attached.index) : content,
    attachments: [...(attached?.[1] ?? "").matchAll(ATTACHMENT)].map(
      ([, name = "", sha256 = ""]): Attachment => ({ name, sha256 }),
    ),
  };
}

export const withFileNames = (content: string) =>
  content.replace(ATTACHMENT, "$1");
