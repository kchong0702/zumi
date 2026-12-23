import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { AddToNote, useAddedTo } from "@/features/experiments";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import type { Experiment } from "../api/experiments";
import styles from "./ExperimentCard.module.css";

export default function ExperimentCard({
  experiment,
  openNote,
}: {
  experiment: Experiment;
  openNote?: string;
}) {
  const { t } = useTranslation();
  const { name, claim, prediction, run, verdict, result, durationMs } =
    experiment;
  const { codePath } = experiment;
  const added = useAddedTo(name, run);
  const status = verdict ?? "running";
  const metric = (named: string) => named.replaceAll("_", " ");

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
      {codePath && (
        <div className={styles.actions}>
          <Link to={`/experiments/${name}`} className={button.outline}>
            {t("chat.experiment.open")}
          </Link>
          <AddToNote
            name={name}
            run={verdict === "failed" ? null : run}
            added={added}
            openNote={openNote}
            className={button.primary}
          />
        </div>
      )}
    </section>
  );
}
