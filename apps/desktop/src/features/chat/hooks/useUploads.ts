import { useMutation, useQuery } from "@tanstack/react-query";
import type { Attachment } from "../lib/attachments";
import {
  deleteUploadMutationOptions,
  uploadQueryOptions,
} from "../queries/uploads";

export function useUpload(attachment: Attachment) {
  return useQuery(uploadQueryOptions(attachment));
}

export function useDeleteUpload() {
  return useMutation(deleteUploadMutationOptions);
}
