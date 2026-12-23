import { Check, Plus } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { HttpError } from "@/shared/api/http";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import { noteLink } from "@/shared/lib/wikiPath";
import type { Experiment } from "../api/experiments";
import {
  useAddedTo,
  useAddToNote,
  useUndoAddToNote,
} from "../hooks/useExperiments";
import styles from "./ExperimentCard.module.css";
import NotePicker from "./NotePicker";

export default function ExperimentCard({
  experiment,
  openNote,
}: {
  experiment: Experiment;
  openNote?: string;
}) {
  const { t } = useTranslation();
  const [picking, setPicking] = useState(false);
  const add = useAddToNote();
  const undo = useUndoAddToNote();
  const { name, claim, prediction, run, verdict, result, durationMs } =
    experiment;
  const { codePath } = experiment;
  const added = useAddedTo(name, run);
  const status = verdict ?? "running";
  const metric = (named: string) => named.replaceAll("_", " ");
  const failed = [add, undo].find(({ isError }) => isError);

  function addTo(path: string) {
    setPicking(false);
    undo.reset();
    if (run) add.mutate({ name, run, note: path });
  }

  return (
    <section
      className={styles.card}
      aria-label={t("chat.experiment.name", { claim })}
    >
      <p className={cn(styles.label, styles[status])}>
        {t(`chat.experiment.status.${status}`)}
      </p>
      <p className={styles.claim}>{claim}</p>
      {Object.keys(result).length > 0 && (
        <table className={styles.results}>
          <tbody>
            {Object.entries(result).map(([logged, value]) => (
              <tr key={logged}>
                <th scope="row">{metric(logged)}</th>
                <td>{value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {verdict && (
        <p className={styles.verdict}>
          {t(`chat.experiment.verdicts.${verdict}`, {
            metric: metric(prediction.metric),
            value: result[prediction.metric],
            needed: t(`chat.experiment.needed.${prediction.operator}`, {
              threshold: prediction.threshold,
            }),
          })}
        </p>
      )}
      <p className={styles.details}>
        {[
          t("chat.agents.researchAgent"),
          "Python",
          durationMs !== null &&
            t("chat.experiment.seconds", {
              seconds: Number((durationMs / 1000).toFixed(1)),
            }),
        ]
          .filter(Boolean)
          .join(" · ")}
      </p>
      {codePath && (
        <p className={styles.details}>
          {t(
            added.length || verdict === "failed"
              ? "chat.experiment.code"
              : "chat.experiment.codeOnly",
            { path: codePath },
          )}
        </p>
      )}
      {added.map(({ note, title }) => (
        <p key={note} className={styles.added}>
          <Check size={14} />
          {t("chat.experiment.addedTo")}
          <Link to={noteLink(note)}>{title}</Link>
          <button
            type="button"
            className={button.quiet}
            disabled={undo.isPending}
            onClick={() => {
              add.reset();
              if (run) undo.mutate({ name, run, note });
            }}
          >
            {t(
              undo.isPending
                ? "chat.experiment.undoing"
                : "chat.experiment.undo",
            )}
          </button>
        </p>
      ))}
      {!added.length && codePath && verdict !== "failed" && (
        <button
          type="button"
          className={cn(button.primary, styles.add)}
          disabled={add.isPending}
          onClick={() => (openNote ? addTo(openNote) : setPicking(true))}
        >
          <Plus size={14} />
          {t(add.isPending ? "chat.experiment.adding" : "chat.experiment.add")}
        </button>
      )}
      {failed && (
        <p role="alert" className={styles.failure}>
          {t(
            failed.error instanceof HttpError && failed.error.status === 409
              ? "chat.experiment.edited"
              : failed === add
                ? "chat.experiment.addFailed"
                : "chat.experiment.undoFailed",
          )}
        </p>
      )}
      <NotePicker
        open={picking}
        onClose={() => setPicking(false)}
        onPick={addTo}
      />
    </section>
  );
}
