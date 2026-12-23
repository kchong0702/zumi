import { Check, Plus } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { HttpError } from "@/shared/api/http";
import button from "@/shared/components/button.module.css";
import { noteLink } from "@/shared/lib/wikiPath";
import {
  type useAddedTo,
  useAddToNote,
  useUndoAddToNote,
} from "../hooks/useExperiment";
import styles from "./AddToNote.module.css";
import NotePicker from "./NotePicker";

export default function AddToNote({
  name,
  run,
  added,
  openNote,
  className,
}: {
  name: string;
  run: string | null;
  added: ReturnType<typeof useAddedTo>;
  openNote?: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const [picking, setPicking] = useState(false);
  const add = useAddToNote();
  const undo = useUndoAddToNote();
  const failed = [add, undo].find(({ isError }) => isError);

  function addTo(path: string) {
    setPicking(false);
    undo.reset();
    if (run) add.mutate({ name, run, note: path });
  }

  return (
    <>
      {added.map(({ note, title, run: shown }) => (
        <p key={note} className={styles.added}>
          <Check size={14} />
          {t("experiments.addedTo")}
          <Link to={noteLink(note)}>{title}</Link>
          <button
            type="button"
            className={button.quiet}
            disabled={undo.isPending}
            onClick={() => {
              add.reset();
              undo.mutate({ name, run: shown, note });
            }}
          >
            {t(undo.isPending ? "experiments.undoing" : "experiments.undo")}
          </button>
        </p>
      ))}
      {!added.length && run && (
        <button
          type="button"
          className={className}
          disabled={add.isPending}
          onClick={() => (openNote ? addTo(openNote) : setPicking(true))}
        >
          <Plus size={14} />
          {t(add.isPending ? "experiments.adding" : "experiments.add")}
        </button>
      )}
      {failed && (
        <p role="alert" className={styles.failure}>
          {t(
            failed.error instanceof HttpError && failed.error.status === 409
              ? "experiments.resultEdited"
              : failed === add
                ? "experiments.addFailed"
                : "experiments.undoFailed",
          )}
        </p>
      )}
      <NotePicker
        open={picking}
        onClose={() => setPicking(false)}
        onPick={addTo}
      />
    </>
  );
}
