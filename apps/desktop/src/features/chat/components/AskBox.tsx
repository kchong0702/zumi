import { Send, Sparkles } from "lucide-react";
import { useState, type FormEvent, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import { MAX_TEXT_LENGTH } from "../api/socket";
import { useSendMessage } from "../hooks/useChat";
import { useChatStore } from "../state/chatStore";
import styles from "./AskBox.module.css";
import ModeSelect from "./ModeSelect";

export default function AskBox({
  variant,
  onSent,
}: {
  variant: "home" | "chat";
  onSent?: () => void;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const mode = useChatStore((state) => state.mode);
  const send = useSendMessage();
  const home = variant === "home";
  const unsendable = !text.trim() || send.isPending;

  const submit = (event: FormEvent | KeyboardEvent) => {
    event.preventDefault();
    if (unsendable) return;
    send.mutate(
      { text: text.trim(), mode },
      {
        onSuccess: () => {
          setText("");
          onSent?.();
        },
      },
    );
  };

  return (
    <form className={home ? styles.home : styles.chat} onSubmit={submit}>
      <div className={styles.box}>
        <textarea
          rows={1}
          className={styles.input}
          value={text}
          aria-label={t(home ? "home.askLabel" : "chat.messageLabel")}
          placeholder={t(
            home ? "home.askPlaceholder" : "chat.messagePlaceholder",
          )}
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
          <ModeSelect side={home ? "bottom" : "top"} />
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
