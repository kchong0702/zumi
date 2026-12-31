import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { create } from "zustand";
import { persist } from "zustand/middleware";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { usageQueryOptions } from "@/shared/api/usage";
import { cn } from "@/shared/lib/cn";
import { money, percentOf, resetTime } from "@/shared/lib/spend";
import styles from "./LimitBanner.module.css";

interface ClosedState {
  day: string | null;
  level: number;
  dailyLimit: number | null;
  close: (day: string, level: number, dailyLimit: number) => void;
}

const useClosedStore = create<ClosedState>()(
  persist(
    (set) => ({
      day: null,
      level: 0,
      dailyLimit: null,
      close: (day, level, dailyLimit) => set({ day, level, dailyLimit }),
    }),
    { name: "zumi:limit-banner" },
  ),
);

export default function LimitBanner() {
  const { t } = useTranslation();
  const usage = useQuery(usageQueryOptions);
  const preferences = useQuery(preferencesQueryOptions);
  const closed = useClosedStore();
  const today = usage.data?.days.at(-1);

  if (!usage.isSuccess || !preferences.isSuccess || !today) return null;

  const { dailyLimit } = preferences.data;
  const percent = percentOf(today.cost, dailyLimit);
  const level = percent >= 95 ? 95 : 80;
  const reached = today.cost >= dailyLimit;

  if (
    !reached &&
    (percent < 80 ||
      (closed.day === today.day &&
        closed.dailyLimit === dailyLimit &&
        closed.level >= level))
  )
    return null;

  return (
    <div role="status" className={cn(styles.banner, reached && styles.reached)}>
      <span className={styles.text}>
        {t(reached ? "usage.banner.reached" : "usage.banner.near", {
          percent,
          limit: money(dailyLimit, usage.data.currency),
        })}{" "}
        <span className={styles.reset}>
          · {t("usage.resets", { time: resetTime(today.day) })}
        </span>
      </span>
      <Link to={reached ? "/usage#limits" : "/usage"} className={styles.link}>
        {t(reached ? "usage.banner.raise" : "usage.banner.view")}
      </Link>
      {!reached && (
        <button
          type="button"
          className={styles.close}
          title={t("common.close")}
          aria-label={t("usage.banner.close")}
          onClick={() => closed.close(today.day, level, dailyLimit)}
        >
          <X size={14} />
        </button>
      )}
    </div>
  );
}
