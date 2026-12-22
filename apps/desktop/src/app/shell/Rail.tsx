import { Table } from "lucide-react";
import { useTranslation } from "react-i18next";
import { NavLink } from "react-router";
import { SignOutButton } from "@/features/auth";
import {
  capabilities,
  useNavigationStore,
  usePinStore,
} from "@/features/navigation";
import button from "@/shared/components/button.module.css";
import ThemeToggle from "@/shared/components/ThemeToggle";
import { cn } from "@/shared/lib/cn";
import styles from "./Rail.module.css";

const itemClass = ({ isActive }: { isActive: boolean }) =>
  cn(button.icon, styles.item, isActive && styles.active);

export default function Rail() {
  const { t } = useTranslation();
  const open = useNavigationStore((state) => state.open);
  const pinned = usePinStore((state) => state.pinned);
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
          title={t("navigation.capabilities")}
          aria-label={t("navigation.capabilities")}
          onClick={() => open("capabilities")}
        >
          <Table />
        </button>
        <div className={styles.divider} />
        {capabilities
          .filter(({ key }) => pinned.includes(key))
          .map(({ key, path, icon: Icon }) => (
            <NavLink
              key={key}
              to={path}
              className={itemClass}
              title={t(`capabilities.${key}.name`)}
              aria-label={t(`capabilities.${key}.name`)}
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
