import type { KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import type { DayUsage } from "@/shared/api/usage";
import { cn } from "@/shared/lib/cn";
import { money } from "@/shared/lib/spend";
import { shortDay } from "../lib/usage";
import card from "./card.module.css";
import styles from "./SpendChart.module.css";

const moveFocus = ({ key, target }: KeyboardEvent) => {
  if (!(target instanceof HTMLElement)) return;
  const next = {
    ArrowLeft: target.previousElementSibling,
    ArrowRight: target.nextElementSibling,
  }[key];
  if (next instanceof HTMLElement) next.focus();
};

export default function SpendChart({
  days,
  limit,
  currency,
}: {
  days: DayUsage[];
  limit: number;
  currency: string;
}) {
  const { t } = useTranslation();
  const top = Math.max(limit, ...days.map(({ cost }) => cost));
  const labels = days.map(({ day }, index) =>
    index === days.length - 1 ? t("usage.today") : shortDay(day),
  );

  return (
    <section className={card.card}>
      <div className={styles.head}>
        <h2 className={card.title}>{t("usage.daily.title")}</h2>
        <span className={styles.legend}>
          {t("usage.daily.limit", { limit: money(limit, currency) })}
        </span>
      </div>
      <div className={styles.chart}>
        <div className={styles.axis} aria-hidden="true">
          <span>{money(top, currency)}</span>
          <span>{money(top / 2, currency)}</span>
          <span>{money(0, currency)}</span>
        </div>
        <div className={styles.plot}>
          <div
            className={styles.limit}
            style={{ bottom: `${(limit / top) * 100}%` }}
          />
          <ol
            className={styles.days}
            aria-label={t("usage.daily.title")}
            onKeyDown={moveFocus}
          >
            {days.map(({ day, runs, cost }, index) => {
              const today = index === days.length - 1;
              return (
                <li
                  key={day}
                  tabIndex={today ? 0 : -1}
                  className={cn(styles.day, today && styles.today)}
                >
                  <div
                    className={styles.bar}
                    style={{ height: `${(cost / top) * 100}%` }}
                  >
                    <span className={styles.tip}>
                      {labels[index]} · {money(cost, currency)} ·{" "}
                      {t("usage.runCount", { count: runs })}
                    </span>
                  </div>
                </li>
              );
            })}
          </ol>
        </div>
      </div>
      <div className={styles.dates} aria-hidden="true">
        <span>{labels[0]}</span>
        <span>{labels[Math.floor(days.length / 2)]}</span>
        <span>{labels.at(-1)}</span>
      </div>
    </section>
  );
}
