import * as Tabs from "@radix-ui/react-tabs";
import { useTranslation } from "react-i18next";
import { HttpError } from "@/shared/api/http";
import { cn } from "@/shared/lib/cn";
import { shortTime } from "@/shared/lib/dates";
import { type ExperimentDetails, RunFailedError } from "../api/experiments";
import styles from "./RunPanel.module.css";

const seconds = (ms: number) => Number((ms / 1000).toFixed(1));

export default function RunPanel({
  experiment: { runs, scriptPath, output },
  running,
  error,
}: {
  experiment: ExperimentDetails;
  running: string | null;
  error: Error | null;
}) {
  const { t } = useTranslation();
  const [latest] = runs;
  return (
    <Tabs.Root defaultValue="output" className={styles.panel}>
      <Tabs.List className={styles.tabs} aria-label={t("experiments.runs")}>
        <Tabs.Trigger value="output" className={styles.tab}>
          {t("experiments.output")}
        </Tabs.Trigger>
        <Tabs.Trigger value="history" className={styles.tab}>
          {t("experiments.history", { count: runs.length })}
        </Tabs.Trigger>
        <span className={styles.where}>{t("experiments.sandbox")}</span>
      </Tabs.List>
      <Tabs.Content
        value="output"
        className={cn(styles.content, styles.followed)}
      >
        <div className={styles.printed}>
          {error && (
            <p role="alert" className={styles.failure}>
              {t(
                error instanceof RunFailedError
                  ? `experiments.runFailures.${error.code}`
                  : error instanceof HttpError && error.status === 429
                    ? "experiments.runFailures.busy"
                    : error instanceof HttpError &&
                        error.code === "daily_limit_reached"
                      ? "experiments.runFailures.limitReached"
                      : "experiments.runFailures.not_started",
              )}
            </p>
          )}
          <pre className={styles.output}>
            {`$ python ${scriptPath}\n${running ?? output}`}
          </pre>
          <p role="status" className={styles.end}>
            {running !== null
              ? t("experiments.runningHint")
              : latest &&
                t(
                  latest.exitCode < 0
                    ? "experiments.ended.stopped"
                    : latest.exitCode > 0
                      ? "experiments.ended.error"
                      : latest.verdict === "failed"
                        ? "experiments.ended.noResult"
                        : "experiments.ended.done",
                  {
                    seconds: seconds(latest.durationMs),
                    code: latest.exitCode,
                  },
                )}
          </p>
        </div>
      </Tabs.Content>
      <Tabs.Content value="history" className={styles.content}>
        <ol className={styles.history}>
          {runs.map((run, index) => (
            <li key={run.run} className={styles.run}>
              <div>
                <p className={styles.who}>
                  {t("experiments.ranBy", {
                    number: runs.length - index,
                    who: t(`experiments.who.${run.startedBy}`),
                  })}
                </p>
                <p className={styles.meta}>
                  {[
                    shortTime(run.startedAt),
                    t("chat.experiment.seconds", {
                      seconds: seconds(run.durationMs),
                    }),
                    ...Object.entries(run.result).map(
                      ([metric, value]) =>
                        `${metric.replaceAll("_", " ")} ${value}`,
                    ),
                    run.changedFiles.length > 0 &&
                      t("experiments.changed", {
                        files: run.changedFiles.join(", "),
                      }),
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
              <span className={cn(styles.verdict, styles[run.verdict])}>
                {t(`experiments.verdicts.${run.verdict}`)}
              </span>
            </li>
          ))}
        </ol>
      </Tabs.Content>
    </Tabs.Root>
  );
}
