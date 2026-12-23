import { ArrowRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import button from "@/shared/components/button.module.css";
import { shortTime } from "@/shared/lib/dates";
import { noteLink } from "@/shared/lib/wikiPath";
import { useNotes } from "../hooks/useNotes";
import { useNotesPanelStore } from "../state/notesPanelStore";
import styles from "./RecentNotes.module.css";

export default function RecentNotes() {
  const { t } = useTranslation();
  const { data: notes, isError, refetch } = useNotes();
  const setOpen = useNotesPanelStore((state) => state.setOpen);

  if (!notes && isError)
    return (
      <div role="alert" className={styles.error}>
        {t("notes.loadFailed")}
        <button
          type="button"
          className={button.outline}
          onClick={() => void refetch()}
        >
          {t("common.retry")}
        </button>
      </div>
    );
  if (!notes?.length) return null;
  return (
    <section className={styles.recent}>
      <div className={styles.head}>
        <h2 className={styles.title}>{t("notes.recent")}</h2>
        <button
          type="button"
          className={button.quiet}
          onClick={() => setOpen(true)}
        >
          {t("notes.all")}
          <ArrowRight size={14} />
        </button>
      </div>
      {notes.slice(0, 5).map((note) => (
        <Link key={note.path} to={noteLink(note.path)} className={styles.row}>
          <span className={styles.text}>
            <span className={styles.name}>{note.title}</span>
            <span className={styles.details}>
              {[
                note.subject,
                shortTime(note.updatedAt),
                t("notes.sourceCount", { count: note.sourceCount }),
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </span>
          <ArrowRight size={14} />
        </Link>
      ))}
    </section>
  );
}
