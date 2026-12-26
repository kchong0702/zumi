import { PanelLeftClose } from "lucide-react";
import { useTranslation } from "react-i18next";
import { CommandsButton } from "@/features/navigation";
import { NotesTree, useNotesPanelStore } from "@/features/notes";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import styles from "./NotesPanel.module.css";

export default function NotesPanel() {
  const { t } = useTranslation();
  const { open, setOpen } = useNotesPanelStore();
  if (!open) return null;
  return (
    <aside className={styles.panel}>
      <div className={styles.head}>
        <h2 className={styles.title}>{t("notes.title")}</h2>
        <button
          type="button"
          className={cn(button.icon, styles.hide)}
          title={t("notes.hide")}
          aria-label={t("notes.hide")}
          onClick={() => setOpen(false)}
        >
          <PanelLeftClose size={14} />
        </button>
      </div>
      <div className={styles.search}>
        <CommandsButton
          className={cn(button.outline, styles.commands)}
          label={t("notes.search")}
        />
      </div>
      <NotesTree />
    </aside>
  );
}
