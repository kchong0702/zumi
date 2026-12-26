import { Table } from "lucide-react";
import { useTranslation } from "react-i18next";
import { NavLink } from "react-router";
import { SignOutButton } from "@/features/auth";
import { pages, useNavigationStore } from "@/features/navigation";
import button from "@/shared/components/button.module.css";
import ThemeToggle from "@/shared/components/ThemeToggle";
import { cn } from "@/shared/lib/cn";
import styles from "./Rail.module.css";

const itemClass = ({ isActive }: { isActive: boolean }) =>
  cn(button.icon, styles.item, isActive && styles.active);

export default function Rail() {
  const { t } = useTranslation();
  const open = useNavigationStore((state) => state.open);
  return (
    <nav className={styles.rail} aria-label={t("shell.mainNav")}>
      <div className={styles.group}>
        <NavLink
          to="/"
          end
          className={({ isActive }) => cn(itemClass({ isActive }), styles.home)}
          title={t("navigation.home")}
          aria-label={t("navigation.home")}
        >
          {t("shell.product").charAt(0)}
        </NavLink>
        <button
          type="button"
          className={button.icon}
          title={t("capabilities.title")}
          aria-label={t("capabilities.title")}
          onClick={() => open("capabilities")}
        >
          <Table />
        </button>
        <div className={styles.divider} />
        {pages.map(({ key, path, icon: Icon }) => (
          <NavLink
            key={key}
            to={path}
            className={itemClass}
            title={t(`navigation.pages.${key}`)}
            aria-label={t(`navigation.pages.${key}`)}
          >
            <Icon />
          </NavLink>
        ))}
      </div>
      <div className={styles.group}>
        <ThemeToggle />
        <SignOutButton />
      </div>
    </nav>
  );
}
