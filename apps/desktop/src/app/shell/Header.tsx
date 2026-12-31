import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router";
import { CommandsButton, capabilityAt } from "@/features/navigation";
import button from "@/shared/components/button.module.css";
import styles from "./Header.module.css";

export default function Header() {
  const { t } = useTranslation();
  const capability = capabilityAt(useLocation().pathname);
  return (
    <header className={styles.header}>
      <div className={styles.breadcrumb}>
        <Link to="/">{t("shell.product")}</Link>
        <span aria-hidden="true">/</span>
        <span className={styles.page}>
          {capability
            ? t(`capabilities.${capability.key}.name`)
            : t("navigation.home")}
        </span>
      </div>
      <CommandsButton className={button.outline} />
    </header>
  );
}
