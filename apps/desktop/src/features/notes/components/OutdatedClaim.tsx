import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import styles from "./OutdatedClaim.module.css";

export default function OutdatedClaim({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  return (
    <mark className={styles.claim}>
      <strong className={styles.label}>{t("notes.outdated")}</strong> {children}
    </mark>
  );
}
