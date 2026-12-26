import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { usageQueryOptions } from "@/shared/api/usage";
import button from "@/shared/components/button.module.css";
import StateMessage from "@/shared/components/StateMessage";
import { resetTime } from "@/shared/lib/spend";
import LimitsForm from "../components/LimitsForm";
import ModelTable from "../components/ModelTable";
import SpendCards from "../components/SpendCards";
import SpendChart from "../components/SpendChart";
import ToolTable from "../components/ToolTable";
import TopRuns from "../components/TopRuns";
import { totalOf } from "../lib/usage";
import styles from "./UsagePage.module.css";

export default function UsagePage() {
  const { t } = useTranslation();
  const usage = useQuery(usageQueryOptions);
  const preferences = useQuery(preferencesQueryOptions);
  const missing = [usage, preferences].filter(({ data }) => !data);
  const failed = missing.some(({ isError }) => isError);
  const today = usage.data?.days.at(-1);

  return (
    <main className={styles.page}>
      <div className={styles.column}>
        <div>
          <h1 className={styles.title}>{t("usage.title")}</h1>
          <p className={styles.subtitle}>{t("usage.subtitle")}</p>
        </div>
        {failed && (
          <StateMessage role="alert">
            {t("usage.loadFailed")}
            <button
              type="button"
              className={button.outline}
              onClick={() => missing.forEach(({ refetch }) => void refetch())}
            >
              {t("common.retry")}
            </button>
          </StateMessage>
        )}
        {missing.length > 0 && !failed && (
          <StateMessage role="status">{t("common.loading")}</StateMessage>
        )}
        {usage.data && preferences.data && today && (
          <>
            <SpendCards
              usage={usage.data}
              today={today}
              limit={preferences.data.dailyLimit}
            />
            {totalOf(usage.data.days).runs === 0 ? (
              <p className={styles.empty}>{t("usage.empty")}</p>
            ) : (
              <>
                <SpendChart
                  days={usage.data.days}
                  limit={preferences.data.dailyLimit}
                  currency={usage.data.currency}
                />
                <div className={styles.tables}>
                  <ModelTable
                    models={usage.data.models}
                    currency={usage.data.currency}
                  />
                  <ToolTable
                    tools={usage.data.tools}
                    currency={usage.data.currency}
                  />
                </div>
                <TopRuns
                  runs={usage.data.topRuns}
                  currency={usage.data.currency}
                />
              </>
            )}
          </>
        )}
        {preferences.data && (
          <LimitsForm
            saved={preferences.data}
            defaults={
              usage.data && {
                runLimit: usage.data.defaultRunLimit,
                dailyLimit: usage.data.defaultDailyLimit,
                currency: usage.data.currency,
              }
            }
            resetsAt={today && resetTime(today.day)}
          />
        )}
      </div>
    </main>
  );
}
