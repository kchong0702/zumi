import { mutationOptions, queryOptions } from "@tanstack/react-query";
import { deleteUpload, fetchUpload } from "../api/uploads";
import type { Attachment } from "../lib/attachments";

export const uploadQueryOptions = (attachment: Attachment) =>
  queryOptions({
    queryKey: ["upload", attachment.sha256, attachment.picture],
    queryFn: ({ signal }) => fetchUpload(attachment, signal),
    staleTime: Infinity,
  });

export const deleteUploadMutationOptions = mutationOptions({
  mutationFn: deleteUpload,
  onSuccess: (_, sha256, __, { client }) =>
    client.setQueriesData({ queryKey: ["upload", sha256] }, null),
});
