import { mutationOptions, queryOptions } from "@tanstack/react-query";
import { deleteUpload, fetchUpload } from "../api/uploads";
import type { FilePart } from "../lib/attachments";

export const uploadQueryOptions = (part: FilePart) =>
  queryOptions({
    queryKey: ["upload", part.source.value, part.type === "image"],
    queryFn: ({ signal }) => fetchUpload(part, signal),
    staleTime: Infinity,
  });

export const deleteUploadMutationOptions = mutationOptions({
  mutationFn: deleteUpload,
  onSuccess: (_, sha256, __, { client }) =>
    client.setQueriesData({ queryKey: ["upload", sha256] }, null),
});
