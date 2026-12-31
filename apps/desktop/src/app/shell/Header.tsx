import { PanelLeftOpen } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useMatch } from "react-router";
import { CommandsButton, capabilityAt } from "@/features/navigation";
import { NoteName, useNotesPanelStore } from "@/features/notes";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import styles from "./Header.module.css";

export default function Header() {
  const { t } = useTranslation();
  const capability = capabilityAt(useLocation().pathname);
  const notePath = useMatch("/notes/*")?.params["*"];
  const experiment = useMatch("/experiments/:name")?.params.name;
  const { open, setOpen } = useNotesPanelStore();

  return (
    <header className={styles.header}>
      <div className={styles.breadcrumb}>
        {!open && (
          <button
            type="button"
            className={cn(button.icon, styles.toggle)}
            title={t("notes.show")}
            aria-label={t("notes.show")}
            onClick={() => setOpen(true)}
          >
            <PanelLeftOpen />
          </button>
        )}
        <Link to="/">{t("shell.product")}</Link>
        <span aria-hidden="true">/</span>
        <span className={styles.page}>
          {notePath ? (
            <NoteName path={notePath} />
          ) : experiment ? (
            t("experiments.breadcrumb", { name: experiment })
          ) : (
            t(
              capability
                ? `capabilities.${capability.key}.name`
                : "navigation.home",
            )
          )}
        </span>
      </div>
      <CommandsButton className={button.outline} />
    </header>
  );
}
