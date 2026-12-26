import { mutationOptions, queryOptions } from "@tanstack/react-query";
import type { ThemeMode } from "@/shared/theme/themeStore";
import {
  fetchFile,
  fetchNote,
  fetchNotes,
  fetchTopics,
  openSavedCopy,
} from "../api/notes";
import { firstFrame } from "../lib/firstFrame";

export const notesQueryOptions = queryOptions({
  queryKey: ["notes"],
  queryFn: ({ signal }) => fetchNotes(signal),
  refetchOnWindowFocus: "always",
  refetchInterval: 30_000,
});

export const noteQueryOptions = (path: string) =>
  queryOptions({
    queryKey: ["note", path],
    queryFn: ({ signal }) => fetchNote(path, signal),
    refetchOnWindowFocus: "always",
    refetchInterval: 30_000,
  });

export const topicsQueryOptions = queryOptions({
  queryKey: ["topics"],
  queryFn: ({ signal }) => fetchTopics(signal),
  refetchOnWindowFocus: "always",
});

export const fileQueryOptions = (path: string) =>
  queryOptions({
    queryKey: ["file", path],
    queryFn: async ({ signal }) => {
      const file = await fetchFile(path, signal);
      return file.type === "image/gif" &&
        matchMedia("(prefers-reduced-motion: reduce)").matches
        ? firstFrame(file)
        : file;
    },
  });

export const diagramQueryOptions = (source: string, theme: ThemeMode) =>
  queryOptions({
    queryKey: ["diagram", source, theme],
    queryFn: async () => {
      const { default: mermaid } = await import("mermaid");
      return mermaid.render("diagram", source, {
        config: { theme: theme === "dark" ? "dark" : "default" },
      });
    },
    staleTime: Infinity,
  });

export const openSavedCopyMutationOptions = mutationOptions({
  mutationFn: openSavedCopy,
});
