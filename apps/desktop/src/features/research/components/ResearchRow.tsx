import { LoaderCircle, Sparkles } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  cancelResearch,
  decidePlan,
  withFileNames,
  type PlanDecision,
} from "@/features/chat";
import { useResearchOn } from "@/features/navigation";
import button from "@/shared/components/button.module.css";
import { timeAgo } from "@/shared/lib/dates";
import type { DeepResearch } from "../api/research";
import { useResearchActions } from "../hooks/useDeepResearch";
import styles from "./ResearchRow.module.css";
import WaitingPlan, { type PlanEdit } from "./WaitingPlan";

const RING = 2 * Math.PI * 11;

export default function ResearchRow({ research }: { research: DeepResearch }) {
  const { t } = useTranslation();
  const researchOn = useResearchOn();
  const [open, setOpen] = useState(false);
  const [stop, setStop] = useState<"asking" | "stopping" | null>(null);
  const [edit, setEdit] = useState<PlanEdit | null>(null);
  const { connected, deciding, failed, refusal, stopFailed } =
    useResearchActions(research);
  const { threadId, runId, interruptId, steps, round, maxRounds } = research;
  const question = withFileNames(research.question);
  const busy = !connected || !!deciding;
  const waiting = research.status === "awaiting_approval";
  const started = !waiting && !!round;
  const done = steps?.filter(({ status }) => status !== "open").length ?? 0;
  const total = steps?.length ?? 0;

  const decide = (decision: PlanDecision) => {
    if (interruptId) decidePlan(threadId, interruptId, decision);
  };

  const status = () => {
    if (deciding?.type === "edit") return t("research.changing");
    if (waiting) return t("research.planReady");
    if (!steps) return t("research.planning");
    if (stop === "stopping" && !stopFailed) return t("research.stopping");
    return round
      ? t("research.round", { round, maxRounds })
      : t("research.gettingReady");
  };

  return (
    <li className={styles.row}>
      <div className={styles.head}>
        {waiting && (
          <span className={styles.badge}>
            <Sparkles size={14} />
          </span>
        )}
        {started && (
          <svg
            role="progressbar"
            aria-label={question}
            aria-valuemin={0}
            aria-valuemax={total}
            aria-valuenow={done}
            className={styles.ring}
            viewBox="0 0 28 28"
          >
            <circle cx="14" cy="14" r="11" />
            {done > 0 && (
              <circle
                cx="14"
                cy="14"
                r="11"
                className={styles.arc}
                strokeDasharray={`${(RING * done) / total} ${RING}`}
              />
            )}
          </svg>
        )}
        {!waiting && !started && (
          <span className={styles.badge}>
            <LoaderCircle size={14} className={styles.spinner} />
          </span>
        )}
        <div className={styles.text}>
          <div className={styles.question}>{question}</div>
          <div className={styles.meta}>
            <span role="status" className={styles.status}>
              {status()}
            </span>
            {steps && ` · ${t("research.steps", { count: total })}`}
            {research.note &&
              ` · ${research.note
                .replace(/\.md$/, "")
                .replaceAll("-", " ")
                .replaceAll("/", " › ")}`}
            {` · ${t("research.asked", { when: timeAgo(research.elapsedS) })}`}
          </div>
        </div>
        <div className={styles.actions}>
          {steps && (
            <button
              type="button"
              className={button.quiet}
              aria-expanded={open}
              onClick={() => setOpen(!open)}
            >
              {waiting && t(open ? "research.hidePlan" : "research.viewPlan")}
              {!waiting &&
                t(open ? "research.hideSteps" : "research.viewSteps")}
            </button>
          )}
          {waiting && (
            <button
              type="button"
              className={button.primary}
              disabled={busy || !researchOn}
              onClick={() => decide({ type: "start" })}
            >
              {t("research.start")}
            </button>
          )}
          {started && (
            <button
              type="button"
              className={button.quiet}
              disabled={!connected}
              onClick={() => setStop("asking")}
            >
              {t("common.cancel")}
            </button>
          )}
        </div>
      </div>
      {open && waiting && interruptId && (
        <WaitingPlan
          research={research}
          busy={busy}
          edit={
            edit?.interruptId === interruptId
              ? edit
              : { interruptId, editing: false, change: "" }
          }
          onEdit={setEdit}
          onDecide={decide}
        />
      )}
      {open && !waiting && (
        <ul className={styles.steps}>
          {steps?.map((step) => (
            <li key={step.question} className={styles.step}>
              <span className={styles[step.status]} />
              {step.question}
              <span className={styles.stepStatus}>
                {t(`research.stepStatus.${step.status}`)}
              </span>
            </li>
          ))}
        </ul>
      )}
      {started && stop === "asking" && (
        <div className={styles.confirm}>
          <span>{t("research.stopQuestion")}</span>
          <button
            type="button"
            className={button.primary}
            disabled={!connected}
            onClick={() => {
              cancelResearch(threadId, runId);
              setStop("stopping");
            }}
          >
            {t("research.stop")}
          </button>
          <button
            type="button"
            className={button.outline}
            onClick={() => setStop(null)}
          >
            {t("research.keepGoing")}
          </button>
        </div>
      )}
      {waiting && refusal && (
        <p role="alert" className={styles.error}>
          {refusal}
        </p>
      )}
      {((waiting && failed) || (stop === "stopping" && stopFailed)) && (
        <p role="alert" className={styles.error}>
          {t("chat.notices.not_done")}
        </p>
      )}
    </li>
  );
}
