import { useContext, useMemo } from "react";
import { useSmoothText } from "@/shared/lib/useSmoothText";
import { citedAnswer } from "../lib/citedAnswer";
import { NoteContext } from "../lib/noteContext";
import NoteBody from "./NoteBody";

export default function NoteAnswer({ children }: { children: string }) {
  const note = useContext(NoteContext);
  const answer = useMemo(() => citedAnswer(children, note), [children, note]);
  const content = useSmoothText(answer.content);
  const shown = useMemo(() => ({ ...answer, content }), [answer, content]);
  return <NoteBody note={shown} />;
}
