import { useContext, useMemo } from "react";
import { citedAnswer } from "../lib/citedAnswer";
import { NoteContext } from "../lib/noteContext";
import NoteBody from "./NoteBody";

export default function NoteAnswer({ children }: { children: string }) {
  const note = useContext(NoteContext);
  const answer = useMemo(() => citedAnswer(children, note), [children, note]);
  return <NoteBody note={answer} />;
}
