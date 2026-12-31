import { Check, LoaderCircle } from "lucide-react";
import type { ComponentType } from "react";
import { useTranslation } from "react-i18next";
import type en from "@/i18n/locales/en.json";
import { isAsked, type Run } from "../state/chatStore";
import Bubble from "./Bubble";
import styles from "./RunReply.module.css";

const AGENTS = new Map<string, keyof typeof en.chat.agents>([
  ["zumi", "zumi"],
  ["sothoth", "researchAgent"],
  ["research-agent", "researchAgent"],
]);

export default function RunReply({
  run,
  Answer,
}: {
  run: Run;
  Answer: ComponentType<{ children: string }>;
}) {
  const { t, i18n } = useTranslation();
  const running = run.state.status === "running";
  const asked = isAsked(run);
  return (
    <>
      {run.parts.map((part, index) => {
        if (part.kind === "step") {
          const next = run.parts[index + 1];
          if (next?.kind === "step" && next.name === part.name) return null;
          if (run.state.status === "waiting" && !part.done) return null;
          const key = `chat.steps.${part.name}`;
          return (
            <p key={part.id} className={styles.step}>
              {running && !part.done ? (
                <LoaderCircle size={12} className={styles.spinner} />
              ) : (
                <Check size={12} />
              )}
              {i18n.exists(key)
                ? t(key as "chat.steps.other")
                : t("chat.steps.other")}
            </p>
          );
        }
        const agent = AGENTS.get(part.agent);
        return (
          agent &&
          part.text && (
            <Bubble
              key={part.id}
              from="assistant"
              at={part.startedAt}
              meta={<span>{t(`chat.agents.${agent}`)}</span>}
            >
              <Answer>{part.text}</Answer>
            </Bubble>
          )
        );
      })}
      {run.state.status === "refused" && (
        <Bubble
          from="assistant"
          at={run.sentAt}
          meta={<span>{t("chat.agents.zumi")}</span>}
        >
          <Answer>{run.state.message}</Answer>
        </Bubble>
      )}
      {asked &&
        (run.state.status === "stopped" || run.state.status === "joined") && (
          <p className={styles.note}>{t(`chat.${run.state.status}`)}</p>
        )}
      {asked && run.state.status === "failed" && (
        <p role="alert" className={styles.failure}>
          {t(`chat.failures.${run.state.reason}`)}
        </p>
      )}
    </>
  );
}
