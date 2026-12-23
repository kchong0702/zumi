import { FileText, Folder } from "lucide-react";
import { useTranslation } from "react-i18next";
import { NavLink } from "react-router";
import type { ListedNote } from "@/shared/api/notes";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import { noteLink } from "@/shared/lib/wikiPath";
import { useLevels, useNotes } from "../hooks/useNotes";
import { notesBySubject } from "../lib/notes";
import LevelDot from "./LevelDot";
import styles from "./NotesTree.module.css";

const LEVELS = ["new", "claimed", "known", "fading"] as const;

function NoteItem({ note }: { note: ListedNote }) {
  const { levelOf } = useLevels();
  const level = levelOf(note);
  return (
    <NavLink
      to={noteLink(note.path)}
      title={note.title}
      className={({ isActive }) => cn(styles.note, isActive && styles.active)}
    >
      <FileText size={12} />
      <span className={styles.name}>{note.title}</span>
      {level && <LevelDot level={level} />}
    </NavLink>
  );
}

export default function NotesTree() {
  const { t } = useTranslation();
  const { data: notes, isError, refetch } = useNotes();
  const levels = useLevels();

  if (!notes)
    return (
      <div role={isError ? "alert" : "status"} className={styles.message}>
        {t(isError ? "notes.loadFailed" : "common.loading")}
        {isError && (
          <button
            type="button"
            className={button.outline}
            onClick={() => void refetch()}
          >
            {t("common.retry")}
          </button>
        )}
      </div>
    );
  if (notes.length === 0)
    return <p className={styles.message}>{t("notes.empty")}</p>;

  const { subjects, others } = notesBySubject(notes);
  return (
    <>
      <nav className={styles.tree} aria-label={t("notes.title")}>
        {subjects.map(({ subject, notes: within }) => (
          <details key={subject} open>
            <summary className={styles.subject}>
              <Folder size={14} />
              <span className={styles.name}>{subject}</span>
            </summary>
            <div className={styles.within}>
              {within.map((note) => (
                <NoteItem key={note.path} note={note} />
              ))}
            </div>
          </details>
        ))}
        {others.map((note) => (
          <NoteItem key={note.path} note={note} />
        ))}
      </nav>
      <div className={styles.legend}>
        {levels.isMissing
          ? t("notes.levelsFailed")
          : LEVELS.map((level) => (
              <span key={level} className={styles.level}>
                <LevelDot level={level} />
                {t(`notes.levels.${level}`)}
              </span>
            ))}
      </div>
    </>
  );
}
