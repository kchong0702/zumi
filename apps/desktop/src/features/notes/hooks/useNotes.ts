import { useMutation, useQuery } from "@tanstack/react-query";
import { useCallback } from "react";
import { notesQueryOptions, type ListedNote } from "@/shared/api/notes";
import { topicsQueryOptions } from "@/shared/api/topics";
import { useThemeStore } from "@/shared/theme/themeStore";
import { levelOf } from "../lib/notes";
import {
  diagramQueryOptions,
  fileQueryOptions,
  noteQueryOptions,
  openSavedCopyMutationOptions,
} from "../queries/notes";

export function useNotes() {
  return useQuery(notesQueryOptions);
}

export function useNote(path: string) {
  return useQuery(noteQueryOptions(path));
}

export function useLevels() {
  const { data: topics, isError } = useQuery(topicsQueryOptions);
  return {
    levelOf: (note: ListedNote) => topics && levelOf(note, topics),
    isMissing: isError && !topics,
  };
}

export function useDiagram(source: string) {
  const theme = useThemeStore((state) => state.mode);
  return useQuery(diagramQueryOptions(source, theme));
}

export function useFile(path: string) {
  return useQuery(fileQueryOptions(path));
}

export function useFileElement(file: Blob) {
  return useCallback(
    (element: HTMLImageElement | HTMLVideoElement | null) => {
      if (!element) return;
      const url = URL.createObjectURL(file);
      element.src = url;
      return () => URL.revokeObjectURL(url);
    },
    [file],
  );
}

export function useOpenSavedCopy() {
  return useMutation(openSavedCopyMutationOptions);
}
