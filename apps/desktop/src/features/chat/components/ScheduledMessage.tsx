import { CalendarClock } from "lucide-react";
import { useTranslation } from "react-i18next";
import { shortTime } from "@/shared/lib/dates";
import styles from "./ScheduledMessage.module.css";

export default function ScheduledMessage({
  at,
  children,
}: {
  at: string;
  children: string;
}) {
  const { t } = useTranslation();
  return (
    <div className={styles.message}>
      <div className={styles.meta}>
        <CalendarClock size={12} />
        {t("chat.scheduled")}
        <time dateTime={at}>{shortTime(at)}</time>
      </div>
      {children}
    </div>
  );
}
