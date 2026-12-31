import { useState } from "react";
import { useTranslation } from "react-i18next";
import { MAX_TEXT_LENGTH, type PlanDecision } from "@/features/chat";
import { useResearchOn } from "@/features/navigation";
import button from "@/shared/components/button.module.css";
import type { DeepResearch } from "../api/research";
import styles from "./WaitingPlan.module.css";

export default function WaitingPlan({
  research,
  busy,
  onDecide,
}: {
  research: DeepResearch;
  busy: boolean;
  onDecide: (decision: PlanDecision) => void;
}) {
  const { t } = useTranslation();
  const researchOn = useResearchOn();
  const [editing, setEditing] = useState(false);
  const [change, setChange] = useState("");

  return (
    <div className={styles.plan}>
      <ol className={styles.steps}>
        {research.steps?.map(({ question }) => (
          <li key={question}>{question}</li>
        ))}
      </ol>
      {editing && researchOn && (
        <form
          className={styles.edit}
          onSubmit={(event) => {
            event.preventDefault();
            if (change.trim() && !busy)
              onDecide({ type: "edit", change: change.trim() });
          }}
        >
          <input
            autoFocus
            className={styles.change}
            value={change}
            aria-label={t("research.change")}
            placeholder={t("research.changePlaceholder")}
            maxLength={MAX_TEXT_LENGTH}
            onChange={(event) => setChange(event.target.value)}
          />
          <button
            type="submit"
            className={button.outline}
            disabled={busy || !change.trim()}
          >
            {t("research.update")}
          </button>
        </form>
      )}
      <div className={styles.actions}>
        <button
          type="button"
          className={button.quiet}
          disabled={!researchOn}
          onClick={() => setEditing(!editing)}
        >
          {t(editing ? "research.cancelEdit" : "research.edit")}
        </button>
        <button
          type="button"
          className={button.quiet}
          disabled={busy}
          onClick={() => onDecide({ type: "discard" })}
        >
          {t("research.discard")}
        </button>
      </div>
    </div>
  );
}
