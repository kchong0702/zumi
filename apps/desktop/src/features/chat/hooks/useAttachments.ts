import { useState } from "react";
import { HttpError } from "@/shared/api/http";
import { MAX_FILE_BYTES, MAX_FILES, uploadFile } from "../api/uploads";
import { attachmentName } from "../lib/attachments";

export type AttachedFile = {
  id: string;
  name: string;
  sha256?: string;
  problem?: "too_many" | "file_too_large" | "unsupported_file" | "failed";
};

function problemOf(error: unknown): AttachedFile["problem"] {
  const code = error instanceof HttpError ? error.code : undefined;
  return code === "file_too_large" || code === "unsupported_file"
    ? code
    : "failed";
}

export function useAttachments() {
  const [files, setFiles] = useState<AttachedFile[]>([]);

  const upload = async (id: string, file: File) => {
    const outcome = await uploadFile(file).catch((error: unknown) => ({
      problem: problemOf(error),
    }));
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
      if (file.size > MAX_FILE_BYTES)
        return { id, name, problem: "file_too_large" as const };
      void upload(id, file);
      return { id, name };
    });
    setFiles((files) => [...files, ...added]);
  };

  return {
    files,
    attachments: files.flatMap(({ name, sha256 }) =>
      sha256 ? [{ name, sha256 }] : [],
    ),
    attach,
    remove: (id: string) =>
      setFiles((files) => files.filter((file) => file.id !== id)),
    clear: () => setFiles([]),
  };
}
