import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { useNavigationStore } from "../state/navigationStore";
import styles from "./ResearchOff.module.css";

export default function ResearchOff({ children }: { children?: ReactNode }) {
  const { t } = useTranslation();
  const open = useNavigationStore((state) => state.open);
  return (
    <div className={styles.notice}>
      <span className={styles.text}>{t("capabilities.researchOff")}</span>
      <button
        type="button"
        className={button.outline}
        onClick={() => open("capabilities")}
      >
        {t("capabilities.open")}
      </button>
      {children}
    </div>
  );
}
