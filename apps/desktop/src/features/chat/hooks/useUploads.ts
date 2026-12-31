import { useMutation, useQuery } from "@tanstack/react-query";
import type { FilePart } from "../lib/attachments";
import {
  deleteUploadMutationOptions,
  uploadQueryOptions,
} from "../queries/uploads";

export function useUpload(part: FilePart) {
  return useQuery(uploadQueryOptions(part));
}

export function useDeleteUpload() {
  return useMutation(deleteUploadMutationOptions);
}
