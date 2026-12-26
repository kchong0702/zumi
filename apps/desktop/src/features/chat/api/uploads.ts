import { http } from "@/shared/api/http";

export const MAX_FILE_BYTES = 20_000_000;
export const MAX_FILES = 10;

export const uploadFile = (file: File) =>
  http.upload<{ sha256: string }>("/api/uploads", file);
