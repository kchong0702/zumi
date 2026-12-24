import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { MAX_TEXT_LENGTH } from "../api/socket";
import { useChatStore, type Run } from "../state/chatStore";
import { splitAttachments, withAttachments } from "../lib/attachments";
import { deleteQueued, editQueued, sendNow } from "../state/connection";
import Bubble from "./Bubble";
import styles from "./UserMessage.module.css";
import UserText from "./UserText";

export default function UserMessage({ run }: { run: Run }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<string | null>(null);
  const connected = useChatStore((state) => state.connection === "connected");
  const queued = run.state.status === "queued";

  const { text, attachments } = splitAttachments(run.text);

  const save = (event: FormEvent) => {
    event.preventDefault();
    if (!draft?.trim()) return;
    editQueued(run.id, withAttachments(draft.trim(), attachments));
    setDraft(null);
  };

  if (queued && draft !== null)
    return (
      <form className={styles.editor} onSubmit={save}>
        <textarea
          autoFocus
          className={styles.input}
          value={draft}
          aria-label={t("chat.editLabel")}
          maxLength={MAX_TEXT_LENGTH}
          onChange={(event) => setDraft(event.target.value)}
        />
        <div className={styles.actions}>
          <button
            type="button"
            className={button.outline}
            onClick={() => setDraft(null)}
          >
            {t("common.cancel")}
          </button>
          <button
            type="submit"
            className={button.primary}
            disabled={!connected || !draft.trim()}
          >
            {t("common.save")}
          </button>
        </div>
      </form>
    );

  return (
    <Bubble
      from="user"
      at={run.sentAt}
      chip={
        run.mode &&
        run.mode !== "normal" && (
          <span className={styles.chip}>
            {t(`chat.modes.${run.mode}.name`)}
          </span>
        )
      }
      meta={
        <>
          {run.state.status === "sending" && t("chat.sending")}
          {run.notice && t(`chat.notices.${run.notice}`)}
          {queued && (
            <>
              <span className={styles.chip}>{t("chat.queued")}</span>
              <button
                type="button"
                className={styles.action}
                disabled={!connected}
                onClick={() => setDraft(text)}
              >
                {t("chat.edit")}
              </button>
              <button
                type="button"
                className={styles.action}
                disabled={!connected}
                onClick={() => deleteQueued(run.id)}
              >
                {t("chat.delete")}
              </button>
              <button
                type="button"
                className={styles.action}
                disabled={!connected}
                onClick={() => sendNow(run.id)}
              >
                {t("chat.sendNow")}
              </button>
            </>
          )}
        </>
      }
    >
      <UserText>{run.text}</UserText>
    </Bubble>
  );
}
