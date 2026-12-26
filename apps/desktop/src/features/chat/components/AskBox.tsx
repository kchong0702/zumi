import { Paperclip, Send, Sparkles } from "lucide-react";
import {
  useRef,
  useState,
  type ClipboardEvent,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { ResearchOff, useResearchOn } from "@/features/navigation";
import button from "@/shared/components/button.module.css";
import LimitBanner from "@/shared/components/LimitBanner";
import { cn } from "@/shared/lib/cn";
import { MAX_TEXT_LENGTH } from "../api/socket";
import { useAttachments } from "../hooks/useAttachments";
import { useSendMessage } from "../hooks/useChat";
import { useFileDrop } from "../hooks/useFileDrop";
import { contentOf } from "../lib/attachments";
import { useChatStore } from "../state/chatStore";
import ApprovalModeSelect from "./ApprovalModeSelect";
import styles from "./AskBox.module.css";
import AttachedFiles from "./AttachedFiles";
import ModeSelect from "./ModeSelect";

interface AskBoxProps {
  variant: "home" | "chat" | "note";
  subject?: string;
  openNote?: string;
  onSent?: () => void;
  children?: ReactNode;
}

function Box({
  variant,
  subject,
  openNote,
  onSent,
  children,
  researchOn,
}: AskBoxProps & { researchOn: boolean }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const mode = useChatStore((state) => state.mode);
  const { files, attachments, attach, remove, clear } = useAttachments();
  const dragging = useFileDrop(attach);
  const picker = useRef<HTMLInputElement>(null);
  const send = useSendMessage();
  const home = variant === "home";
  const menuSide = home ? "bottom" : "top";
  const unsendable =
    (!text.trim() && !attachments.length) ||
    attachments.length < files.length ||
    send.isPending;

  const submit = (event: FormEvent | KeyboardEvent) => {
    event.preventDefault();
    if (unsendable) return;
    send.mutate(
      {
        content: contentOf(text.trim(), attachments),
        mode: researchOn ? mode : "normal",
        subject,
        openNote,
      },
      {
        onSuccess: () => {
          setText("");
          clear();
          onSent?.();
        },
      },
    );
  };

  const paste = (event: ClipboardEvent) => {
    const { files: pasted, types } = event.clipboardData;
    if (
      !pasted.length ||
      (types.includes("text/plain") && types.includes("text/html"))
    )
      return;
    event.preventDefault();
    attach([...pasted]);
  };

  return (
    <form
      className={cn(
        styles[variant],
        subject === undefined ? styles.zumi : styles.subject,
      )}
      onSubmit={submit}
    >
      <LimitBanner />
      <div className={styles.box}>
        {files.length > 0 && (
          <div className={styles.files}>
            <AttachedFiles files={files} onRemove={remove} />
          </div>
        )}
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
              ? t(
                  home
                    ? researchOn
                      ? "home.askPlaceholder"
                      : "home.askPlaceholderResearchOff"
                    : "chat.messagePlaceholder",
                )
              : t("chat.askAbout", { subject })
          }
          maxLength={MAX_TEXT_LENGTH}
          onChange={(event) => setText(event.target.value)}
          onPaste={paste}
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
          <input
            ref={picker}
            type="file"
            multiple
            hidden
            onChange={(event) => {
              attach([...(event.target.files ?? [])]);
              event.target.value = "";
            }}
          />
          <button
            type="button"
            className={styles.attach}
            aria-label={t("chat.attachments.attach")}
            title={t("chat.attachments.attach")}
            onClick={() => picker.current?.click()}
          >
            <Paperclip size={16} />
          </button>
          {subject === undefined ? (
            <>
              <ApprovalModeSelect side={menuSide} />
              <span className={styles.gap} />
              {researchOn && <ModeSelect side={menuSide} />}
            </>
          ) : (
            !text && !files.length && children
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
        {dragging && (
          <div className={styles.drop}>{t("chat.attachments.drop")}</div>
        )}
      </div>
      {send.isError && (
        <p role="alert" className={styles.error}>
          {t("chat.openFailed")}
        </p>
      )}
    </form>
  );
}

export default function AskBox(props: AskBoxProps) {
  const researchOn = useResearchOn();
  if (props.subject !== undefined && !researchOn)
    return (
      <div className={styles[props.variant]}>
        <ResearchOff>{props.children}</ResearchOff>
      </div>
    );
  return <Box {...props} researchOn={researchOn} />;
}
