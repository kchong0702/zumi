import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { HttpError } from "@/shared/api/http";
import { MAX_FILE_BYTES, MAX_FILES, uploadFile } from "../api/uploads";
import { attachmentName } from "../lib/attachments";
import { readyPicture } from "../lib/readyPicture";

export type AttachedFile = {
  id: string;
  name: string;
  sha256?: string;
  picture?: boolean;
  problem?: "too_many" | "file_too_large" | "unsupported_file" | "failed";
};

async function send(file: File): Promise<Partial<AttachedFile>> {
  let ready: Blob = file;
  if (file.type.startsWith("image/") && file.type !== "image/svg+xml") {
    try {
      ready = await readyPicture(file);
    } catch {
      return { problem: "unsupported_file" };
    }
  }
  if (ready.size > MAX_FILE_BYTES) return { problem: "file_too_large" };
  const { sha256, mediaType } = await uploadFile(ready);
  return { sha256, picture: mediaType.startsWith("image/") };
}

function problemOf(error: unknown): AttachedFile["problem"] {
  const code = error instanceof HttpError ? error.code : undefined;
  return code === "file_too_large" || code === "unsupported_file"
    ? code
    : "failed";
}

export function useAttachments() {
  const queryClient = useQueryClient();
  const [files, setFiles] = useState<AttachedFile[]>([]);

  const upload = async (id: string, file: File) => {
    const outcome: Partial<AttachedFile> = await send(file).catch(
      (error: unknown) => ({ problem: problemOf(error) }),
    );
    if (outcome.sha256)
      void queryClient.invalidateQueries({
        queryKey: ["upload", outcome.sha256],
      });
    setFiles((files) =>
      files.map((file) => (file.id === id ? { ...file, ...outcome } : file)),
    );
  };

  const attach = (picked: File[]) => {
    const added = picked.map((file, index) => {
      const id = crypto.randomUUID();
      const name = attachmentName(file.name);
      if (files.length + index >= MAX_FILES)
        return { id, name, problem: "too_many" as const };
      void upload(id, file);
      return { id, name };
    });
    setFiles((files) => [...files, ...added]);
  };

  return {
    files,
    attachments: files.flatMap(({ name, sha256, picture = false }) =>
      sha256 ? [{ name, sha256, picture }] : [],
    ),
    attach,
    remove: (id: string) =>
      setFiles((files) => files.filter((file) => file.id !== id)),
    clear: () => setFiles([]),
  };
}
