import { useTranslation } from "react-i18next";
import type { ModelCost } from "@/shared/api/usage";
import { money } from "@/shared/lib/spend";
import { modelsByAgent, shortTokens } from "../lib/usage";
import card from "./card.module.css";
import styles from "./table.module.css";

export default function ModelTable({
  models,
  currency,
}: {
  models: ModelCost[];
  currency: string;
}) {
  const { t } = useTranslation();
  return (
    <section className={card.card}>
      <h2 className={card.title}>{t("usage.models.title")}</h2>
      {models.length === 0 ? (
        <p className={card.note}>{t("usage.models.empty")}</p>
      ) : (
        <div className={styles.scroller}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th scope="col">{t("usage.models.agent")}</th>
                <th scope="col">{t("usage.models.model")}</th>
                <th scope="col" className={styles.number}>
                  {t("usage.models.tokens")}
                </th>
                <th scope="col" className={styles.number}>
                  {t("usage.cost")}
                </th>
              </tr>
            </thead>
            <tbody>
              {modelsByAgent(models).map(({ agent, model, tokens, cost }) => (
                <tr key={`${agent} ${model}`}>
                  <td>{t(`chat.agents.${agent}`)}</td>
                  <td className={styles.quiet}>
                    {model ?? t("usage.models.unknown")}
                  </td>
                  <td className={styles.number}>{shortTokens(tokens)}</td>
                  <td className={styles.number}>
                    {cost ? money(cost, currency) : t("usage.noPrice")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
