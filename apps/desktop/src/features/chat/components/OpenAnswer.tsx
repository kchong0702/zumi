import { useState } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { MAX_TEXT_LENGTH } from "../api/socket";
import styles from "./OpenAnswer.module.css";

export default function OpenAnswer({
  marking,
  onAnswer,
}: {
  marking: boolean;
  onAnswer: (text: string) => void;
}) {
  const { t } = useTranslation();
  const [answer, setAnswer] = useState("");

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onAnswer(answer.trim());
      }}
    >
      <textarea
        rows={2}
        className={styles.input}
        value={answer}
        aria-label={t("chat.quiz.answerLabel")}
        placeholder={t("chat.quiz.answerLabel")}
        maxLength={MAX_TEXT_LENGTH}
        readOnly={marking}
        onChange={(event) => setAnswer(event.target.value)}
      />
      <div className={styles.row}>
        <span role="status">{marking && t("chat.quiz.marking")}</span>
        <button
          type="submit"
          className={button.outline}
          disabled={!answer.trim() || marking}
        >
          {t("chat.quiz.answer")}
        </button>
      </div>
    </form>
  );
}
