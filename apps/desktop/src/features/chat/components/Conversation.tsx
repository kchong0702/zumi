import { Fragment, useEffect, type ComponentType, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import StateMessage from "@/shared/components/StateMessage";
import ApprovalSurface from "./ApprovalSurface";
import AskBox from "./AskBox";
import Bubble from "./Bubble";
import ExperimentCard from "./ExperimentCard";
import QuizCard from "./QuizCard";
import RunReply from "./RunReply";
import RunStatus from "./RunStatus";
import ScheduledMessage from "./ScheduledMessage";
import UserMessage from "./UserMessage";
import UserText from "./UserText";
import ZumiAnswer from "./ZumiAnswer";
import {
  useConversation,
  useOlderMessages,
  useSteadyScroll,
} from "../hooks/useChat";
import { partsOf, textOf } from "../lib/attachments";
import styles from "./Conversation.module.css";

export default function Conversation({
  subject,
  openNote,
  Answer = ZumiAnswer,
  children,
}: {
  subject?: string;
  openNote?: string;
  Answer?: ComponentType<{ children: string }>;
  children?: ReactNode;
}) {
  const { t } = useTranslation();
  const {
    entries,
    running,
    sending,
    history,
    experiments,
    quizzes,
    approvals,
    error,
    retry,
  } = useConversation(subject);
  const setSentinel = useOlderMessages(history);
  const [scroller, setScroller] = useSteadyScroll();

  useEffect(() => {
    if (sending) scroller?.scrollTo({ top: 0 });
  }, [scroller, sending]);

  if (error && !history.data)
    return (
      <StateMessage role="alert">
        {t("chat.loadFailed")}
        <button type="button" className={button.outline} onClick={retry}>
          {t("common.retry")}
        </button>
      </StateMessage>
    );
  if (!history.data)
    return <StateMessage role="status">{t("common.loading")}</StateMessage>;

  return (
    <>
      {children}
      <div
        ref={setScroller}
        className={styles.scroller}
        role="log"
        aria-label={t("chat.conversation")}
        tabIndex={0}
      >
        <div className={styles.list}>
          {history.hasNextPage && (
            <div ref={setSentinel} className={styles.older}>
              {history.isFetchNextPageError ? (
                <button
                  type="button"
                  className={button.quiet}
                  onClick={() => void history.fetchNextPage()}
                >
                  {t("chat.olderFailed")} {t("common.retry")}
                </button>
              ) : (
                t("common.loading")
              )}
            </div>
          )}
          {entries.length === 0 && (
            <p className={styles.empty}>
              {subject === undefined
                ? t("chat.empty")
                : t("chat.subjectEmpty", { subject })}
            </p>
          )}
          {entries.map((entry) =>
            entry.kind === "run" ? (
              <Fragment key={entry.run.id}>
                {entry.run.content.length > 0 && (
                  <UserMessage run={entry.run} />
                )}
                <RunReply run={entry.run} Answer={Answer} />
              </Fragment>
            ) : entry.kind === "experiment" ? (
              <ExperimentCard
                key={entry.experiment.run ?? entry.experiment.name}
                experiment={entry.experiment}
                openNote={openNote}
              />
            ) : entry.kind === "quiz" ? (
              <QuizCard key={entry.quiz.id} quiz={entry.quiz} />
            ) : entry.kind === "approval" ? (
              <ApprovalSurface
                key={entry.approval.id}
                approval={entry.approval}
              />
            ) : entry.message.scheduled ? (
              <ScheduledMessage
                key={entry.message.id}
                at={entry.message.createdAt}
              >
                {textOf(entry.message.content)}
              </ScheduledMessage>
            ) : (
              <Bubble
                key={entry.message.id}
                from={entry.message.role}
                at={entry.message.createdAt}
              >
                {entry.message.role === "user" ? (
                  <UserText content={partsOf(entry.message.content)} />
                ) : (
                  <Answer>{textOf(entry.message.content)}</Answer>
                )}
              </Bubble>
            ),
          )}
          {experiments.isError && (
            <p role="alert" className={styles.empty}>
              {t("chat.experiment.loadFailed")}{" "}
              <button
                type="button"
                className={button.quiet}
                onClick={() => void experiments.refetch()}
              >
                {t("common.retry")}
              </button>
            </p>
          )}
          {approvals.isError && (
            <p role="alert" className={styles.empty}>
              {t("chat.approval.loadFailed")}{" "}
              <button
                type="button"
                className={button.quiet}
                onClick={() => void approvals.refetch()}
              >
                {t("common.retry")}
              </button>
            </p>
          )}
          {quizzes.isError && (
            <p role="alert" className={styles.empty}>
              {t("chat.quiz.loadFailed")}{" "}
              <button
                type="button"
                className={button.quiet}
                onClick={() => void quizzes.refetch()}
              >
                {t("common.retry")}
              </button>
            </p>
          )}
        </div>
      </div>
      <RunStatus running={running} sending={sending} />
      <AskBox variant="chat" subject={subject} openNote={openNote} />
    </>
  );
}
