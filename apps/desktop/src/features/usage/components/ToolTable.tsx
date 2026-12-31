import { useTranslation } from "react-i18next";
import type en from "@/i18n/locales/en.json";
import type { ToolCost } from "@/shared/api/usage";
import { cn } from "@/shared/lib/cn";
import { money } from "@/shared/lib/spend";
import card from "./card.module.css";
import styles from "./table.module.css";

const MANY_FAILURES = 20;

const nameOf = (tool: string) =>
  tool.charAt(0).toUpperCase() + tool.slice(1).replaceAll("_", " ");

export default function ToolTable({
  tools,
  currency,
}: {
  tools: ToolCost[];
  currency: string;
}) {
  const { t, i18n } = useTranslation();

  const providerName = (provider: string) => {
    const key = `usage.tools.providers.${provider}`;
    return i18n.exists(key)
      ? t(
          key as `usage.tools.providers.${keyof typeof en.usage.tools.providers}`,
        )
      : provider;
  };

  return (
    <section className={card.card}>
      <h2 className={card.title}>{t("usage.tools.title")}</h2>
      {tools.length === 0 ? (
        <p className={card.note}>{t("usage.tools.empty")}</p>
      ) : (
        <div className={styles.scroller}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th scope="col">{t("usage.tools.tool")}</th>
                <th scope="col" className={styles.number}>
                  {t("usage.tools.calls")}
                </th>
                <th scope="col" className={styles.number}>
                  {t("usage.tools.failed")}
                </th>
                <th scope="col" className={styles.number}>
                  {t("usage.cost")}
                </th>
              </tr>
            </thead>
            <tbody>
              {tools.map(({ tool, provider, calls, failures, cost }) => (
                <tr key={`${tool} ${provider}`}>
                  <td>
                    {nameOf(tool)}
                    {provider && (
                      <span className={styles.quiet}>
                        {" · "}
                        {providerName(provider)}
                      </span>
                    )}
                  </td>
                  <td className={styles.number}>{calls.toLocaleString()}</td>
                  <td
                    className={cn(
                      styles.number,
                      failures >= MANY_FAILURES && styles.failing,
                    )}
                  >
                    {failures.toLocaleString()}
                  </td>
                  <td className={styles.number}>
                    {cost === null ? t("usage.noPrice") : money(cost, currency)}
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
