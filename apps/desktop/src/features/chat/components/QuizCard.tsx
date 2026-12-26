import { useTranslation } from "react-i18next";
import { HttpError } from "@/shared/api/http";
import { cn } from "@/shared/lib/cn";
import type { Quiz } from "../api/quizzes";
import { useAnswerQuiz } from "../hooks/useQuizzes";
import OpenAnswer from "./OpenAnswer";
import styles from "./QuizCard.module.css";

export default function QuizCard({ quiz }: { quiz: Quiz }) {
  const { t } = useTranslation();
  const send = useAnswerQuiz();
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
                    disabled={answer !== null || send.isPending}
                    onClick={() =>
                      send.mutate({
                        quizId: id,
                        answer: { question: index + 1, choice: place + 1 },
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
                marking={send.isPending}
                onAnswer={(text) =>
                  send.mutate({
                    quizId: id,
                    answer: { question: index + 1, text },
                  })
                }
              />
            )}
            {!answer &&
              send.isError &&
              send.variables.answer.question === index + 1 && (
                <p role="alert" className={styles.failure}>
                  {t(
                    send.error instanceof HttpError &&
                      send.error.code === "daily_limit_reached"
                      ? "chat.quiz.limitReached"
                      : "chat.quiz.notSaved",
                  )}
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
