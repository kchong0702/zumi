import { Sparkles, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Conversation, contentOf, useSendMessage } from "@/features/chat";
import { useResearchOn } from "@/features/navigation";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import NoteAnswer from "./NoteAnswer";
import styles from "./SubjectChat.module.css";

export default function SubjectChat({
  subject,
  openNote,
  onClose,
}: {
  subject: string;
  openNote: string;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const send = useSendMessage();
  const researchOn = useResearchOn();
  return (
    <aside className={styles.panel} aria-label={t("notes.chat", { subject })}>
      <div className={styles.head}>
        <div className={styles.titles}>
          <h2 className={styles.title}>{t("notes.chat", { subject })}</h2>
          <p className={styles.scope}>{t("notes.chatScope", { subject })}</p>
        </div>
        {researchOn && (
          <button
            type="button"
            className={cn(button.outline, styles.quiz)}
            disabled={send.isPending}
            onClick={() =>
              send.mutate({
                content: contentOf(t("notes.quizMeOnThis"), []),
                mode: "normal",
                subject,
                openNote,
              })
            }
          >
            <Sparkles size={14} />
            {t("notes.quizMe")}
          </button>
        )}
        <button
          type="button"
          className={button.icon}
          title={t("notes.closeChat")}
          aria-label={t("notes.closeChat")}
          onClick={onClose}
        >
          <X />
        </button>
      </div>
      <div className={styles.body}>
        <Conversation
          subject={subject}
          openNote={openNote}
          Answer={NoteAnswer}
        />
      </div>
    </aside>
  );
}
