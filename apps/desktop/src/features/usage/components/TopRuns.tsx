import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { withFileNames } from "@/features/chat";
import type { RunCost } from "@/shared/api/usage";
import { shortDate } from "@/shared/lib/dates";
import { money } from "@/shared/lib/spend";
import { shortTokens } from "../lib/usage";
import card from "./card.module.css";
import styles from "./TopRuns.module.css";

export default function TopRuns({
  runs,
  currency,
}: {
  runs: RunCost[];
  currency: string;
}) {
  const { t } = useTranslation();
  return (
    <section className={card.card}>
      <h2 className={card.title}>{t("usage.runs.title")}</h2>
      {runs.length === 0 && (
        <p className={card.note}>{t("usage.runs.empty")}</p>
      )}
      <ul className={styles.runs}>
        {runs.map(({ runId, kind, question, finishedAt, tokens, cost }) => {
          const row = (
            <>
              <span className={styles.text}>
                <span className={styles.question}>
                  {question
                    ? withFileNames(question)
                    : t("usage.runs.noQuestion")}
                </span>
                <span className={styles.detail}>
                  {t("usage.runs.detail", {
                    kind: t(`usage.runs.kinds.${kind}`),
                    tokens: shortTokens(tokens),
                    date: shortDate(finishedAt),
                  })}
                </span>
              </span>
              <span className={styles.cost}>
                {cost ? money(cost, currency) : t("usage.noPrice")}
              </span>
            </>
          );
          return (
            <li key={runId}>
              {kind === "general" || kind === "research" ? (
                <Link to="/chat" className={styles.run}>
                  {row}
                </Link>
              ) : (
                <div className={styles.run}>{row}</div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
