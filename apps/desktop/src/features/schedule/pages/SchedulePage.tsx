import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import button from "@/shared/components/button.module.css";
import StateMessage from "@/shared/components/StateMessage";
import ScheduleRow from "../components/ScheduleRow";
import { schedulesQueryOptions } from "../queries/schedules";
import styles from "./SchedulePage.module.css";

export default function SchedulePage() {
  const { t } = useTranslation();
  const { data, isError, refetch } = useQuery(schedulesQueryOptions);
  return (
    <main className={styles.page}>
      <div className={styles.column}>
        <h1 className={styles.title}>{t("schedule.title")}</h1>
        <p className={styles.subtitle}>{t("schedule.subtitle")}</p>
        {isError && (
          <StateMessage role="alert">
            {t("schedule.loadFailed")}
            <button
              type="button"
              className={button.outline}
              onClick={() => void refetch()}
            >
              {t("common.retry")}
            </button>
          </StateMessage>
        )}
        {!data && !isError && (
          <StateMessage role="status">{t("common.loading")}</StateMessage>
        )}
        {data?.length === 0 && (
          <div className={styles.empty}>
            <p>{t("schedule.empty")}</p>
            <p className={styles.example}>{t("schedule.example")}</p>
            <Link to="/chat" className={button.primary}>
              {t("schedule.openChat")}
            </Link>
          </div>
        )}
        {data && data.length > 0 && (
          <>
            <ul className={styles.rows}>
              {data.map((schedule) => (
                <ScheduleRow key={schedule.id} schedule={schedule} />
              ))}
            </ul>
            <p className={styles.more}>
              {t("schedule.more")}{" "}
              <Link to="/chat" className={styles.link}>
                {t("schedule.openChat")}
              </Link>
            </p>
          </>
        )}
      </div>
    </main>
  );
}
