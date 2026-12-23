import { queryOptions } from "@tanstack/react-query";
import { http } from "./http";

export interface ListedNote {
  path: string;
  subject: string | null;
  title: string;
  updatedAt: string;
  sourceCount: number;
  experiments: { name: string; run: string }[];
}

export const notesQueryOptions = queryOptions({
  queryKey: ["notes"],
  queryFn: ({ signal }) => http.get<ListedNote[]>("/api/wiki/notes", signal),
  refetchOnWindowFocus: "always",
  refetchInterval: 30_000,
});
