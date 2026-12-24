import { Send, Sparkles } from "lucide-react";
import {
  useState,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import { MAX_TEXT_LENGTH } from "../api/socket";
import { useSendMessage } from "../hooks/useChat";
import { useChatStore } from "../state/chatStore";
import ApprovalModeSelect from "./ApprovalModeSelect";
import styles from "./AskBox.module.css";
import ModeSelect from "./ModeSelect";

export default function AskBox({
  variant,
  subject,
  openNote,
  onSent,
  children,
}: {
  variant: "home" | "chat" | "note";
  subject?: string;
  openNote?: string;
  onSent?: () => void;
  children?: ReactNode;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const mode = useChatStore((state) => state.mode);
  const send = useSendMessage();
  const home = variant === "home";
  const menuSide = home ? "bottom" : "top";
  const unsendable = !text.trim() || send.isPending;

  const submit = (event: FormEvent | KeyboardEvent) => {
    event.preventDefault();
    if (unsendable) return;
    send.mutate(
      { text: text.trim(), mode, subject, openNote },
      {
        onSuccess: () => {
          setText("");
          onSent?.();
        },
      },
    );
  };

  return (
    <form
      className={cn(
        styles[variant],
        subject === undefined ? styles.zumi : styles.subject,
      )}
      onSubmit={submit}
    >
      <div className={styles.box}>
        <textarea
          rows={1}
          autoFocus={variant === "chat" && subject !== undefined}
          className={styles.input}
          value={text}
          aria-label={
            subject === undefined
              ? t(home ? "home.askLabel" : "chat.messageLabel")
              : t("chat.askAbout", { subject })
          }
          placeholder={
            subject === undefined
              ? t(home ? "home.askPlaceholder" : "chat.messagePlaceholder")
              : t("chat.askAbout", { subject })
          }
          maxLength={MAX_TEXT_LENGTH}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            )
              submit(event);
          }}
        />
        <div className={styles.controls}>
          {subject === undefined ? (
            <>
              <ApprovalModeSelect side={menuSide} />
              <span className={styles.gap} />
              <ModeSelect side={menuSide} />
            </>
          ) : (
            !text && children
          )}
          {home ? (
            <button
              type="submit"
              className={cn(button.primary, styles.ask)}
              disabled={unsendable}
            >
              <Sparkles size={14} />
              {t("home.ask")}
            </button>
          ) : (
            <button
              type="submit"
              className={cn(button.primary, styles.send)}
              aria-label={t("chat.send")}
              disabled={unsendable}
            >
              <Send />
            </button>
          )}
        </div>
      </div>
      {send.isError && (
        <p role="alert" className={styles.error}>
          {t("chat.openFailed")}
        </p>
      )}
    </form>
  );
}
