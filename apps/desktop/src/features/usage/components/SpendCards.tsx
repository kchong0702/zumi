import { useTranslation } from "react-i18next";
import type { DayUsage, UsageSummary } from "@/shared/api/usage";
import { cn } from "@/shared/lib/cn";
import { money, percentOf, resetTime } from "@/shared/lib/spend";
import { AGENTS, modelsByAgent, shortTokens, totalOf } from "../lib/usage";
import card from "./card.module.css";
import styles from "./SpendCards.module.css";

export default function SpendCards({
  usage,
  today,
  limit,
}: {
  usage: UsageSummary;
  today: DayUsage;
  limit: number;
}) {
  const { t } = useTranslation();
  const percent = percentOf(today.cost, limit);
  const tokens = AGENTS.map((agent) => ({
    agent,
    count: modelsByAgent(usage.models)
      .filter((model) => model.agent === agent)
      .reduce((sum, model) => sum + model.tokens, 0),
  }));

  return (
    <section className={styles.cards} aria-label={t("usage.spend")}>
      <div className={cn(card.card, styles.card)}>
        <h2 className={styles.name}>{t("usage.today")}</h2>
        <div className={styles.value}>
          {money(today.cost, usage.currency)}{" "}
          <span className={styles.limit}>
            {t("usage.ofLimit", { limit: money(limit, usage.currency) })}
          </span>
        </div>
        <div className={styles.meter} aria-hidden="true">
          <div
            className={cn(
              percent >= 80 && styles.near,
              today.cost >= limit && styles.reached,
            )}
            style={{ width: `${Math.min(percent, 100)}%` }}
          />
        </div>
        <div className={styles.detail}>
          {t("usage.resets", { time: resetTime(today.day) })}
        </div>
      </div>
      {(["week", "month"] as const).map((period) => {
        const { cost, runs } = totalOf(
          period === "week" ? usage.days.slice(-7) : usage.days,
        );
        return (
          <div key={period} className={cn(card.card, styles.card)}>
            <h2 className={styles.name}>{t(`usage.${period}`)}</h2>
            <div className={styles.value}>{money(cost, usage.currency)}</div>
            <div className={styles.detail}>
              {t("usage.runCount", { count: runs })}
            </div>
          </div>
        );
      })}
      <div className={cn(card.card, styles.card)}>
        <h2 className={styles.name}>{t("usage.tokens")}</h2>
        <div className={styles.value}>
          {shortTokens(tokens.reduce((sum, { count }) => sum + count, 0))}
        </div>
        <div className={styles.detail}>
          {tokens
            .filter(({ count }) => count > 0)
            .map(({ agent, count }) =>
              t("usage.agentTokens", {
                tokens: shortTokens(count),
                agent: t(`chat.agents.${agent}`),
              }),
            )
            .join(" · ")}
        </div>
      </div>
    </section>
  );
}
