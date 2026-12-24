import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import ExternalLink from "@/shared/components/ExternalLink";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import type { Approval, ApprovalDecision } from "../api/approvals";
import { MAX_TEXT_LENGTH } from "../api/socket";
import { useApprovalActions } from "../hooks/useApprovals";
import { approvalFields, editedArgs } from "../lib/approvalFields";
import { decideApproval } from "../state/connection";
import styles from "./ApprovalCard.module.css";
import ApprovalFields from "./ApprovalFields";
import ProviderRequests from "./ProviderRequests";

export default function ApprovalCard({ approval }: { approval: Approval }) {
  const { t, i18n } = useTranslation();
  const [draft, setDraft] = useState<Record<string, string> | null>(null);
  const { tool, args, target, reason, question, status, canAlwaysAllow } =
    approval;
  const { busy, failed } = useApprovalActions(approval);
  const waiting = status === "waiting";
  const done = status === "allowed" || status === "auto" || status === "always";
  const action = `chat.approval.actions.${tool}`;
  const named = (
    i18n.exists(action) ? action : "chat.approval.actions.other"
  ) as "chat.approval.actions.other";
  const title = t(waiting ? `${named}.question` : `${named}.name`, {
    tool: tool.replaceAll("_", " "),
  });
  const forwards = tool === "gmail_forward" && target !== null;
  const fields = approvalFields(args, forwards ? {} : target);
  const editable = fields.filter((field) => field.editable);
  const changesEvent =
    tool === "google_calendar_update_event" ||
    tool === "google_calendar_delete_event";
  const notes = target
    ? [
        "startTime" in args &&
          !("endTime" in args) &&
          t("chat.approval.notes.sameLength"),
        target.oneOfSeries === true && t("chat.approval.notes.oneOfSeries"),
        changesEvent &&
          Array.isArray(target.recurrenceData) &&
          t("chat.approval.notes.series"),
        changesEvent &&
          Array.isArray(target.attendees) &&
          target.attendees.length > 0 &&
          t("chat.approval.notes.guests"),
        tool === "gmail_send_draft" && t("chat.approval.notes.draftFiles"),
        target.shortened === true && t("chat.approval.notes.shortened"),
      ].filter((note) => typeof note === "string")
    : [];
  const label = (name: string) => {
    const key = `chat.approval.fields.${name}`;
    return i18n.exists(key)
      ? t(key as "chat.approval.fields.to")
      : name.replaceAll(/_|(?=[A-Z])/g, " ").toLowerCase();
  };

  const decide = (decision: ApprovalDecision) =>
    decideApproval(approval.threadId, approval.id, decision);

  const save = (event: FormEvent) => {
    event.preventDefault();
    if (draft) decide({ type: "edit", args: editedArgs(args, draft) });
  };

  return (
    <section
      className={cn(styles.card, waiting && styles.waiting)}
      aria-label={title}
    >
      <p className={cn(styles.label, styles[status])}>
        {t(`chat.approval.status.${status}`)}
      </p>
      <p className={styles.title}>{title}</p>
      {reason && (waiting || done) && <p className={styles.note}>{reason}</p>}
      {requests ? (
        (waiting || done) && (
          <ProviderRequests
            requests={requests}
            answers={waiting ? null : args}
            onAnswer={onEdit}
            onDeny={onDeny}
          />
        )
      ) : !waiting && !done ? null : waiting && draft ? (
        <form onSubmit={save}>
          {editable.map(({ name, long }) => (
            <label key={name} className={styles.edit}>
              {label(name)}
              <textarea
                rows={long ? 4 : 1}
                className={styles.input}
                value={draft[name]}
                maxLength={MAX_TEXT_LENGTH}
                readOnly={busy}
                onChange={(event) =>
                  setDraft({ ...draft, [name]: event.target.value })
                }
              />
            </label>
          ))}
          <div className={styles.actions}>
            <button type="submit" className={button.primary} disabled={busy}>
              {t("chat.approval.allowEdited")}
            </button>
            <button
              type="button"
              className={button.outline}
              disabled={busy}
              onClick={() => setDraft(null)}
            >
              {t("common.cancel")}
            </button>
          </div>
        </form>
      ) : (
        <>
          <ApprovalFields fields={fields} label={label} />
          {forwards && (
            <div className={styles.quoted}>
              <p className={styles.label}>{t("chat.approval.forwarded")}</p>
              <ApprovalFields
                fields={approvalFields({}, target)}
                label={label}
              />
            </div>
          )}
          {notes.map((note) => (
            <p key={note} className={styles.note}>
              {note}
            </p>
          ))}
          {typeof target?.link === "string" && (
            <p className={styles.note}>
              <ExternalLink href={target.link} className={styles.link}>
                {t("chat.approval.notes.open")}
              </ExternalLink>
            </p>
          )}
          {waiting && question && (
            <div className={styles.question}>
              <p className={styles.label}>
                {t("chat.approval.asks", { provider: question.provider })}
              </p>
              <p className={styles.title}>{question.title}</p>
              <Markdown>{question.message}</Markdown>
              <div className={styles.actions}>
                {question.choices.map(({ value, label, kind }) => (
                  <button
                    key={value}
                    type="button"
                    className={
                      kind === "once" ? button.primary : button.outline
                    }
                    disabled={busy}
                    onClick={() => decide({ type: "choose", choice: value })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
          )}
          {waiting && !question && (
            <div className={styles.actions}>
              <button
                type="button"
                className={button.primary}
                disabled={busy}
                onClick={() => decide({ type: "allow" })}
              >
                {t("chat.approval.allow")}
              </button>
              {canAlwaysAllow && (
                <button
                  type="button"
                  className={button.outline}
                  disabled={busy}
                  onClick={() => decide({ type: "always_allow" })}
                >
                  {t("chat.approval.alwaysAllow")}
                </button>
              )}
              {editable.length > 0 && (
                <button
                  type="button"
                  className={button.outline}
                  disabled={busy}
                  onClick={() =>
                    setDraft(
                      Object.fromEntries(
                        editable.map(({ name, value }) => [
                          name,
                          String(value),
                        ]),
                      ),
                    )
                  }
                >
                  {t("chat.edit")}
                </button>
              )}
              <button
                type="button"
                className={button.outline}
                disabled={busy}
                onClick={() => decide({ type: "deny" })}
              >
                {t("chat.approval.deny")}
              </button>
            </div>
          )}
        </>
      )}
      {failed && (
        <p role="alert" className={styles.failure}>
          {t("chat.notices.not_done")}
        </p>
      )}
    </section>
  );
}
