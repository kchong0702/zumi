import { useTranslation } from "react-i18next";
import { Outlet } from "react-router";
import { SignOutButton } from "@/features/auth";
import ThemeToggle from "@/shared/components/ThemeToggle";
import styles from "./AppShell.module.css";

export default function AppShell() {
  const { t } = useTranslation();
  return (
    <div className={styles.shell}>
      <header className={styles.header}>
        <span className={styles.product}>{t("shell.product")}</span>
        <ThemeToggle />
        <SignOutButton />
      </header>
      <div className={styles.content}>
        <Outlet />
      </div>
    </div>
  );
}
