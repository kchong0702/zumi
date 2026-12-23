import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { MAX_TEXT_LENGTH } from "../api/socket";
import { useSendMessage } from "../hooks/useChat";
import styles from "./OpenAnswer.module.css";

export default function OpenAnswer({
  question,
  subject,
  openNote,
  onSent,
}: {
  question: string;
  subject?: string;
  openNote?: string;
  onSent: () => void;
}) {
  const { t } = useTranslation();
  const [answer, setAnswer] = useState("");
  const send = useSendMessage();

  const submit = (event: FormEvent) => {
    event.preventDefault();
    send.mutate(
      {
        text: t("chat.quiz.myAnswer", { question, answer: answer.trim() }),
        mode: "normal",
        subject,
        openNote,
      },
      {
        onSuccess: () => {
          setAnswer("");
          onSent();
        },
      },
    );
  };

  return (
    <form onSubmit={submit}>
      <textarea
        rows={2}
        className={styles.input}
        value={answer}
        aria-label={t("chat.quiz.answerLabel")}
        placeholder={t("chat.quiz.answerLabel")}
        maxLength={MAX_TEXT_LENGTH / 2}
        onChange={(event) => setAnswer(event.target.value)}
      />
      <div className={styles.row}>
        <span>{t("chat.quiz.markedInChat")}</span>
        <button
          type="submit"
          className={button.outline}
          disabled={!answer.trim() || send.isPending}
        >
          {t("chat.quiz.answer")}
        </button>
      </div>
    </form>
  );
}
