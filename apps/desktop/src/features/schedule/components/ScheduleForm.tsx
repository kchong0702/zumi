import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { HttpError } from "@/shared/api/http";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import {
  DAYS,
  MAX_TASK_LENGTH,
  type Schedule,
  type When,
} from "../api/schedules";
import { dayName, placeOf } from "../lib/when";
import { changeScheduleMutationOptions } from "../queries/schedules";
import styles from "./ScheduleForm.module.css";

const REPEATS: When["repeats"][] = ["once", "weekly", "monthly"];

export default function ScheduleForm({
  schedule,
  onClose,
}: {
  schedule: Schedule;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [opened] = useState(schedule);
  const [task, setTask] = useState(opened.task);
  const [repeats, setRepeats] = useState(opened.when.repeats);
  const [time, setTime] = useState(opened.when.time);
  const [date, setDate] = useState(
    opened.when.repeats === "once" ? opened.when.date : "",
  );
  const [days, setDays] = useState(
    opened.when.repeats === "weekly" ? opened.when.days : [],
  );
  const [day, setDay] = useState(
    opened.when.repeats === "monthly" ? opened.when.day : 1,
  );
  const { mutate, isPending, error } = useMutation(
    changeScheduleMutationOptions,
  );
  const place = placeOf(opened.timezone);

  const problem = () => {
    const status = error instanceof HttpError ? error.status : null;
    if (status === 409) return t("schedule.changedWhileEditing");
    return t(status === 422 ? "schedule.timePassed" : "schedule.saveFailed");
  };

  const save = (event: FormEvent) => {
    event.preventDefault();
    mutate(
      {
        id: opened.id,
        version: opened.version,
        task: task.trim(),
        when: {
          once: { repeats: "once" as const, date, time },
          weekly: { repeats: "weekly" as const, days, time },
          monthly: { repeats: "monthly" as const, day, time },
        }[repeats],
      },
      { onSuccess: onClose },
    );
  };

  return (
    <form className={styles.form} onSubmit={save}>
      <h2 className={styles.title}>{t("schedule.edit")}</h2>
      <label className={styles.field}>
        {t("schedule.task")}
        <textarea
          autoFocus
          required
          className={styles.input}
          rows={3}
          value={task}
          maxLength={MAX_TASK_LENGTH}
          onChange={(event) => setTask(event.target.value)}
        />
      </label>
      <div className={styles.fields}>
        <label className={styles.field}>
          {t("schedule.repeats")}
          <select
            className={styles.input}
            value={repeats}
            onChange={(event) => {
              const chosen = REPEATS.find(
                (each) => each === event.target.value,
              );
              if (chosen) setRepeats(chosen);
            }}
          >
            {REPEATS.map((each) => (
              <option key={each} value={each}>
                {t(`schedule.repeat.${each}`)}
              </option>
            ))}
          </select>
        </label>
        {repeats === "once" && (
          <label className={styles.field}>
            {t("schedule.date")}
            <input
              required
              type="date"
              className={styles.input}
              value={date}
              onChange={(event) => setDate(event.target.value)}
            />
          </label>
        )}
        {repeats === "monthly" && (
          <label className={styles.field}>
            {t("schedule.day")}
            <select
              className={styles.input}
              value={day}
              onChange={(event) => setDay(Number(event.target.value))}
            >
              {Array.from({ length: 31 }, (_, index) => (
                <option key={index} value={index + 1}>
                  {index + 1}
                </option>
              ))}
            </select>
          </label>
        )}
        <label className={styles.field}>
          {t("schedule.time")}
          <input
            required
            type="time"
            className={styles.input}
            value={time}
            onChange={(event) => setTime(event.target.value)}
          />
        </label>
      </div>
      {repeats === "weekly" && (
        <div
          role="group"
          aria-label={t("schedule.days")}
          className={styles.days}
        >
          {DAYS.map((each) => (
            <button
              key={each}
              type="button"
              className={cn(styles.day, days.includes(each) && styles.chosen)}
              aria-label={dayName(each, "long")}
              aria-pressed={days.includes(each)}
              onClick={() =>
                setDays(
                  days.includes(each)
                    ? days.filter((other) => other !== each)
                    : [...days, each],
                )
              }
            >
              {dayName(each, "short")}
            </button>
          ))}
        </div>
      )}
      {repeats === "monthly" && day > 28 && (
        <p className={styles.note}>{t("schedule.monthEnd")}</p>
      )}
      {place && (
        <p className={styles.note}>{t("schedule.placeTime", { place })}</p>
      )}
      {error && (
        <p role="alert" className={styles.error}>
          {problem()}
        </p>
      )}
      <div className={styles.actions}>
        <button type="button" className={button.outline} onClick={onClose}>
          {t("common.cancel")}
        </button>
        <button
          type="submit"
          className={button.primary}
          disabled={
            isPending ||
            !task.trim() ||
            (repeats === "weekly" && days.length === 0)
          }
        >
          {t("common.save")}
        </button>
      </div>
    </form>
  );
}
