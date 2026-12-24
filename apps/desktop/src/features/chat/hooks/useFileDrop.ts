import { useEffect, useEffectEvent, useState } from "react";

const SHOWN_MS = 500;

export function useFileDrop(onFiles: (files: File[]) => void) {
  const [dragging, setDragging] = useState(false);
  const drop = useEffectEvent(onFiles);

  useEffect(() => {
    let hide: ReturnType<typeof setTimeout>;
    const over = (event: DragEvent) => {
      if (!event.dataTransfer?.types.includes("Files")) return;
      clearTimeout(hide);
      hide = setTimeout(() => setDragging(false), SHOWN_MS);
      setDragging(true);
    };
    const dropped = (event: DragEvent) => {
      clearTimeout(hide);
      setDragging(false);
      const files = [...(event.dataTransfer?.files ?? [])];
      if (files.length) drop(files);
    };
    window.addEventListener("dragover", over);
    window.addEventListener("drop", dropped);
    return () => {
      clearTimeout(hide);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", dropped);
    };
  }, []);

  return dragging;
}
