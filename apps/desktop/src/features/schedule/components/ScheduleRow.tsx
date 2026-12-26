import { useMutation } from "@tanstack/react-query";
import { Pencil, Trash2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { HttpError } from "@/shared/api/http";
import button from "@/shared/components/button.module.css";
import Dialog from "@/shared/components/Dialog";
import toggle from "@/shared/components/switch.module.css";
import { cn } from "@/shared/lib/cn";
import { shortTime } from "@/shared/lib/dates";
import type { Schedule } from "../api/schedules";
import { describeWhen, placeOf } from "../lib/when";
import {
  changeScheduleMutationOptions,
  deleteScheduleMutationOptions,
} from "../queries/schedules";
import ScheduleForm from "./ScheduleForm";
import styles from "./ScheduleRow.module.css";

export default function ScheduleRow({ schedule }: { schedule: Schedule }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState<"edit" | "delete" | null>(null);
  const change = useMutation(changeScheduleMutationOptions);
  const remove = useMutation(deleteScheduleMutationOptions);
  const { id, version, task, when, timezone, status, nextRunAt, lastRun } =
    schedule;
  const on = change.isPending ? change.variables.enabled : status === "on";
  const place = placeOf(timezone);

  const problem = () => {
    const code = change.error instanceof HttpError ? change.error.status : null;
    if (code === 409) return t("schedule.changed");
    return t(code === 422 ? "schedule.resumePassed" : "schedule.saveFailed");
  };

  return (
    <li className={styles.row}>
      <div className={styles.head}>
        <div className={cn(styles.text, status !== "on" && styles.off)}>
          <div className={styles.when}>
            {describeWhen(t, when)}
            {place && ` (${t("schedule.place", { place })})`}
          </div>
          <div className={styles.task}>{task}</div>
          <div className={styles.meta}>
            {[
              nextRunAt && t("schedule.next", { at: shortTime(nextRunAt) }),
              status !== "on" && t(`schedule.status.${status}`),
              status === "on" &&
                when.repeats === "once" &&
                t("schedule.runsOnce"),
              lastRun &&
                t("schedule.last", {
                  at: shortTime(lastRun.at),
                  result: t(`schedule.results.${lastRun.result}`),
                }),
            ]
              .filter(Boolean)
              .join(" · ")}
          </div>
        </div>
        <div className={styles.actions}>
          <button
            type="button"
            className={button.icon}
            title={t("schedule.edit")}
            aria-label={t("schedule.edit")}
            onClick={() => setOpen("edit")}
          >
            <Pencil size={14} />
          </button>
          <button
            type="button"
            className={button.icon}
            title={t("schedule.delete")}
            aria-label={t("schedule.delete")}
            onClick={() => setOpen("delete")}
          >
            <Trash2 size={14} />
          </button>
          {(status === "on" || status === "paused") && (
            <button
              type="button"
              role="switch"
              aria-checked={on}
              aria-label={t("schedule.switch", { task })}
              title={t(on ? "schedule.pause" : "schedule.resume")}
              className={cn(toggle.switch, styles.switch)}
              disabled={change.isPending}
              onClick={() => change.mutate({ id, version, enabled: !on })}
            />
          )}
        </div>
      </div>
      {open === "delete" && (
        <div className={styles.confirm}>
          <span>{t("schedule.deleteQuestion")}</span>
          <button
            type="button"
            className={button.primary}
            disabled={remove.isPending}
            onClick={() => remove.mutate(id)}
          >
            {t("schedule.delete")}
          </button>
          <button
            type="button"
            className={button.outline}
            onClick={() => setOpen(null)}
          >
            {t("common.cancel")}
          </button>
        </div>
      )}
      {change.isError && (
        <p role="alert" className={styles.error}>
          {problem()}
        </p>
      )}
      {remove.isError && (
        <p role="alert" className={styles.error}>
          {t("schedule.deleteFailed")}
        </p>
      )}
      <Dialog
        label={t("schedule.edit")}
        open={open === "edit"}
        onClose={() => setOpen(null)}
        className={styles.dialog}
      >
        <ScheduleForm schedule={schedule} onClose={() => setOpen(null)} />
      </Dialog>
    </li>
  );
}
