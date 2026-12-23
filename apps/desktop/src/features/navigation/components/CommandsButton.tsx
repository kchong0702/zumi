import { Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useNavigationStore } from "../state/navigationStore";
import styles from "./CommandsButton.module.css";

export default function CommandsButton({
  className,
  label,
}: {
  className: string;
  label?: string;
}) {
  const { t } = useTranslation();
  const open = useNavigationStore((state) => state.open);
  return (
    <button
      type="button"
      className={className}
      onClick={() => open("commands")}
    >
      <Search size={14} />
      {label ?? t("navigation.commands")}
      <kbd className={styles.shortcut}>
        {navigator.userAgent.includes("Mac") ? "⌘K" : "Ctrl K"}
      </kbd>
    </button>
  );
}
