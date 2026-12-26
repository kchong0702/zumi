import { useEffect } from "react";

function stay(event: DragEvent) {
  if (event.dataTransfer?.types.includes("Files")) event.preventDefault();
}

export function useStayOnDrop() {
  useEffect(() => {
    window.addEventListener("dragover", stay);
    window.addEventListener("drop", stay);
    return () => {
      window.removeEventListener("dragover", stay);
      window.removeEventListener("drop", stay);
    };
  }, []);
}
