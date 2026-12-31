import { http, HttpError } from "@/shared/api/http";
import type { FilePart } from "../lib/attachments";

export const MAX_FILE_BYTES = 20_000_000;
export const MAX_FILES = 10;

export const uploadFile = (file: Blob) =>
  http.upload<{ sha256: string; mediaType: string }>("/api/uploads", file);

export const fetchUpload = ({ type, source }: FilePart, signal: AbortSignal) =>
  http
    .file(
      `/api/uploads/${source.value}/content`,
      signal,
      type === "image" ? "GET" : "HEAD",
    )
    .catch((error: unknown) => {
      if (error instanceof HttpError && error.status === 404) return null;
      throw error;
    });

export const deleteUpload = (sha256: string) =>
  http.delete<{ sha256: string }>(`/api/uploads/${sha256}`);
