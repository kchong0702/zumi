import { ArrowRight } from "lucide-react";
import { useState, type FormEvent, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";
import {
  MAX_TEXT_LENGTH,
  contentOf,
  textOf,
  useChatStore,
  useSendMessage,
} from "@/features/chat";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import styles from "./ResearchForm.module.css";

const DEPTHS = ["quick", "deep"] as const;

export default function ResearchForm() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [question, setQuestion] = useState("");
  const [depth, setDepth] = useState<(typeof DEPTHS)[number]>("quick");
  const send = useSendMessage();
  const latest = useChatStore((state) =>
    state.runs.findLast(({ mode }) => mode === "deep_research"),
  );
  const unsendable = !question.trim() || send.isPending;

  const submit = (event: FormEvent | KeyboardEvent) => {
    event.preventDefault();
    if (unsendable) return;
    send.mutate(
      {
        content: contentOf(question.trim(), []),
        mode: depth === "deep" ? "deep_research" : "research",
      },
      {
        onSuccess: () => {
          setQuestion("");
          if (depth === "quick") void navigate("/chat");
        },
      },
    );
  };

  return (
    <form className={styles.form} onSubmit={submit}>
      <textarea
        rows={2}
        className={styles.question}
        value={question}
        aria-label={t("research.question")}
        placeholder={t("research.placeholder")}
        maxLength={MAX_TEXT_LENGTH}
        onChange={(event) => setQuestion(event.target.value)}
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
        <fieldset className={styles.depths}>
          <legend className="visually-hidden">{t("research.depth")}</legend>
          {DEPTHS.map((value) => (
            <label key={value} className={styles.depth}>
              <input
                type="radio"
                name="depth"
                className="visually-hidden"
                checked={depth === value}
                onChange={() => setDepth(value)}
              />
              {t(`research.depths.${value}.name`)}
            </label>
          ))}
        </fieldset>
        <span className={styles.hint}>
          {t(`research.depths.${depth}.hint`)}
        </span>
        <button
          type="submit"
          className={cn(button.primary, styles.submit)}
          disabled={unsendable}
        >
          {t(`research.depths.${depth}.submit`)}
          <ArrowRight size={14} />
        </button>
      </div>
      {send.isError && (
        <p role="alert" className={styles.error}>
          {t("chat.openFailed")}
        </p>
      )}
      {latest?.state.status === "failed" && (
        <p role="alert" className={styles.error}>
          {t("research.startFailed", {
            question: textOf(latest.content),
          })}
        </p>
      )}
    </form>
  );
}
