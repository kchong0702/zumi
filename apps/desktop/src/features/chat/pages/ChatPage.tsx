import { Fragment } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import Markdown from "@/shared/components/Markdown";
import StateMessage from "@/shared/components/StateMessage";
import AskBox from "../components/AskBox";
import Bubble from "../components/Bubble";
import RunReply from "../components/RunReply";
import RunStatus from "../components/RunStatus";
import UserMessage from "../components/UserMessage";
import {
  useConversation,
  useOlderMessages,
  useSteadyScroll,
} from "../hooks/useChat";
import styles from "./ChatPage.module.css";

export default function ChatPage() {
  const { t } = useTranslation();
  const { entries, running, sending, history, error, retry } =
    useConversation();
  const setSentinel = useOlderMessages(history);
  const scroller = useSteadyScroll({ entries, history });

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
    <main className={styles.page}>
      <div className={styles.head}>
        <h1 className={styles.title}>{t("chat.title")}</h1>
      </div>
      <div
        ref={scroller}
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
            <p className={styles.empty}>{t("chat.empty")}</p>
          )}
          {entries.map((entry) =>
            entry.kind === "run" ? (
              <Fragment key={entry.run.id}>
                <UserMessage run={entry.run} />
                <RunReply run={entry.run} />
              </Fragment>
            ) : (
              <Bubble
                key={entry.message.id}
                from={entry.message.role}
                at={entry.message.createdAt}
              >
                {entry.message.role === "user" ? (
                  entry.message.content
                ) : (
                  <Markdown>{entry.message.content}</Markdown>
                )}
              </Bubble>
            ),
          )}
        </div>
      </div>
      <RunStatus running={running} sending={sending} />
      <AskBox
        variant="chat"
        onSent={() => scroller.current?.scrollTo({ top: 0 })}
      />
    </main>
  );
}
