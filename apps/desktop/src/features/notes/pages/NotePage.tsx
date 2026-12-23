import { MessageSquare } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useParams } from "react-router";
import { AskBox } from "@/features/chat";
import button from "@/shared/components/button.module.css";
import StateMessage from "@/shared/components/StateMessage";
import { cn } from "@/shared/lib/cn";
import { shortDate } from "@/shared/lib/dates";
import NoteBody from "../components/NoteBody";
import SourceList from "../components/SourceList";
import SubjectChat from "../components/SubjectChat";
import { useLevels, useNote } from "../hooks/useNotes";
import { NoteContext } from "../lib/noteContext";
import styles from "./NotePage.module.css";

function OpenNote({ path }: { path: string }) {
  const { t } = useTranslation();
  const { data: note, isError, refetch } = useNote(path);
  const levels = useLevels();

  if (!note && isError)
    return (
      <StateMessage role="alert">
        {t("notes.openFailed")}
        <button
          type="button"
          className={button.outline}
          onClick={() => void refetch()}
        >
          {t("common.retry")}
        </button>
      </StateMessage>
    );
  if (!note)
    return <StateMessage role="status">{t("common.loading")}</StateMessage>;

  const level = levels.isMissing ? "missing" : levels.levelOf(note);
  return (
    <main key={path} className={styles.page}>
      <article className={styles.note}>
        <div className={styles.top}>
          {level && (
            <span className={cn(styles.level, styles[level])}>
              {t(`notes.levels.${level}`)}
            </span>
          )}
          {t("notes.refreshed", { date: shortDate(note.updatedAt) })} ·{" "}
          {t("notes.sourceCount", { count: note.sourceCount })}
        </div>
        {!/^# /m.test(note.content) && (
          <h1 className={styles.title}>{note.title}</h1>
        )}
        <NoteBody note={note} />
        <SourceList note={note} />
      </article>
    </main>
  );
}

export default function NotePage() {
  const { t } = useTranslation();
  const path = useParams()["*"] ?? "";
  const { data: note } = useNote(path);
  const [chatOpen, setChatOpen] = useState(false);
  const subject = path.includes("/") ? path.split("/")[0] : undefined;

  return (
    <div className={styles.layout}>
      <div className={styles.reading}>
        <OpenNote path={path} />
        {note && subject && !chatOpen && (
          <div className={styles.ask}>
            <AskBox
              key={subject}
              variant="note"
              subject={subject}
              openNote={path}
              onSent={() => setChatOpen(true)}
            >
              <button
                type="button"
                className={button.outline}
                onClick={() => setChatOpen(true)}
              >
                <MessageSquare size={14} />
                {t("notes.openChat")}
              </button>
            </AskBox>
          </div>
        )}
      </div>
      {subject && chatOpen && (
        <NoteContext value={note ?? null}>
          <SubjectChat
            key={subject}
            subject={subject}
            openNote={path}
            onClose={() => setChatOpen(false)}
          />
        </NoteContext>
      )}
    </div>
  );
}
