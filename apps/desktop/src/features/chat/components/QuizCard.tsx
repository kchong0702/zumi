import { useTranslation } from "react-i18next";
import { cn } from "@/shared/lib/cn";
import type { Quiz } from "../api/quizzes";
import { usePickOption } from "../hooks/useQuizzes";
import OpenAnswer from "./OpenAnswer";
import styles from "./QuizCard.module.css";

export default function QuizCard({
  quiz,
  subject,
  openNote,
  onSent,
}: {
  quiz: Quiz;
  subject?: string;
  openNote?: string;
  onSent: () => void;
}) {
  const { t } = useTranslation();
  const pick = usePickOption();
  const { id, topic, check, questions, level } = quiz;
  const current = questions.findIndex(({ answer }) => !answer);

  return (
    <section
      className={styles.card}
      aria-label={t(check ? "chat.quiz.check" : "chat.quiz.name", { topic })}
    >
      {questions
        .slice(0, current === -1 ? undefined : current + 1)
        .map(({ question, options, answer }, index) => (
          <div key={index} className={styles.question}>
            <p className={cn(styles.label, !check && styles.quiz)}>
              {check
                ? t("chat.quiz.check", { topic })
                : `${t("chat.quiz.name", { topic })} · ${t("chat.quiz.position", { number: index + 1, count: questions.length })}`}
            </p>
            <p className={styles.text}>{question}</p>
            {options.length > 0 && (
              <div className={styles.options}>
                {options.map((option, place) => (
                  <button
                    key={option}
                    type="button"
                    className={cn(
                      styles.option,
                      answer?.choice === place + 1 &&
                        (answer.right ? styles.right : styles.wrong),
                    )}
                    aria-pressed={answer?.choice === place + 1}
                    disabled={answer !== null || pick.isPending}
                    onClick={() =>
                      pick.mutate({
                        quizId: id,
                        question: index + 1,
                        choice: place + 1,
                      })
                    }
                  >
                    {option}
                  </button>
                ))}
              </div>
            )}
            {answer?.text && <p className={styles.answer}>{answer.text}</p>}
            {answer && (
              <p className={answer.right ? styles.good : styles.bad}>
                {t(answer.right ? "chat.quiz.right" : "chat.quiz.wrong")}
                {!(answer.right && answer.choice) && ` ${answer.reason}`}
                {check && level && ` ${t(`chat.quiz.checkLevels.${level}`)}`}
              </p>
            )}
            {!answer && options.length === 0 && (
              <OpenAnswer
                question={question}
                subject={subject}
                openNote={openNote}
                onSent={onSent}
              />
            )}
            {!answer && pick.isError && (
              <p role="alert" className={styles.failure}>
                {t("chat.quiz.notSaved")}
              </p>
            )}
          </div>
        ))}
      {!check && level && (
        <p className={styles.result}>
          {t(`chat.quiz.levels.${level}`, {
            right: questions.filter(({ answer }) => answer?.right).length,
            count: questions.length,
          })}
        </p>
      )}
    </section>
  );
}
