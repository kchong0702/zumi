import { useContext, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import ExternalLink from "@/shared/components/ExternalLink";
import Markdown from "@/shared/components/Markdown";
import button from "@/shared/components/button.module.css";
import type { ProviderRequest, RequestedField } from "../api/approvals";
import { ApprovalState } from "../hooks/useApprovals";
import styles from "./ApprovalCard.module.css";

const optionsOf = (field: RequestedField) =>
  field.oneOf?.map((option) => [option.const, option.title]) ??
  field.enum?.map((value, index) => [value, field.enumNames?.[index] ?? value]);

const isNumber = ({ type }: RequestedField) =>
  type === "number" || type === "integer";

const fieldsOf = (request: ProviderRequest) =>
  request.mode === "form"
    ? Object.entries(request.requested_schema.properties)
    : [];

export default function ProviderRequests({
  requests,
  answers,
  onAnswer,
  onDeny,
}: {
  requests: Record<string, ProviderRequest>;
  answers: Record<string, unknown> | null;
  onAnswer?: (args: Record<string, unknown>) => void;
  onDeny?: () => void;
}) {
  const { t } = useTranslation();
  const { busy } = useContext(ApprovalState);
  const entries = Object.entries(requests);
  const [values, setValues] = useState(() =>
    Object.fromEntries(
      entries.map(([key, request]) => [
        key,
        Object.fromEntries(
          fieldsOf(request).map(([name, field]) => [
            name,
            field.type === "boolean"
              ? field.default === true
              : String(field.default ?? ""),
          ]),
        ),
      ]),
    ),
  );

  const shown = (field: RequestedField, value: unknown) => {
    if (value === undefined || value === null || value === "")
      return t("chat.approval.nothing");
    if (typeof value === "boolean")
      return t(value ? "chat.approval.yes" : "chat.approval.no");
    const option = optionsOf(field)?.find(([option]) => option === value);
    return option ? option[1] : String(value);
  };

  const send = (event: FormEvent) => {
    event.preventDefault();
    onAnswer?.(
      Object.fromEntries(
        entries.map(([key, request]) => [
          key,
          request.mode === "form"
            ? Object.fromEntries(
                fieldsOf(request)
                  .filter(([name]) => values[key]?.[name] !== "")
                  .map(([name, field]) => {
                    const value = values[key]?.[name];
                    return [name, isNumber(field) ? Number(value) : value];
                  }),
              )
            : null,
        ]),
      ),
    );
  };

  const asked = entries.map(([key, request]) => {
    const required = new Set(
      request.mode === "form" ? request.requested_schema.required : [],
    );
    const answered = answers?.[key];
    const given =
      typeof answered === "object" && answered !== null
        ? (answered as Record<string, unknown>)
        : {};
    return (
      <div key={key} className={styles.question}>
        <Markdown>{request.message}</Markdown>
        {request.mode === "url" && !answers && (
          <p className={styles.note}>
            <ExternalLink href={request.url} className={styles.link}>
              {t("chat.approval.openPage")}
            </ExternalLink>
          </p>
        )}
        {answers ? (
          <dl className={styles.fields}>
            {fieldsOf(request).map(([name, field]) => (
              <div key={name} className={styles.field}>
                <dt>{field.title ?? name}</dt>
                <dd>{shown(field, given[name])}</dd>
              </div>
            ))}
          </dl>
        ) : (
          fieldsOf(request).map(([name, field]) => {
            const value = values[key]?.[name] ?? "";
            const set = (next: string | boolean) =>
              setValues({ ...values, [key]: { ...values[key], [name]: next } });
            const options = optionsOf(field);
            const title = (
              <>
                {field.title ?? name}
                {required.has(name) && " *"}
              </>
            );
            return field.type === "boolean" ? (
              <label key={name} className={styles.check}>
                <input
                  type="checkbox"
                  checked={value === true}
                  onChange={(event) => set(event.target.checked)}
                />
                {title}
              </label>
            ) : (
              <label key={name} className={styles.edit}>
                {title}
                {options ? (
                  <select
                    className={styles.input}
                    value={String(value)}
                    required={required.has(name)}
                    onChange={(event) => set(event.target.value)}
                  >
                    <option value="">{t("chat.approval.pick")}</option>
                    {options.map(([option, label]) => (
                      <option key={option} value={option}>
                        {label}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    type={isNumber(field) ? "number" : "text"}
                    step={field.type === "number" ? "any" : undefined}
                    className={styles.input}
                    value={String(value)}
                    required={required.has(name)}
                    onChange={(event) => set(event.target.value)}
                  />
                )}
                {field.description && (
                  <span className={styles.hint}>{field.description}</span>
                )}
              </label>
            );
          })
        )}
      </div>
    );
  });

  if (answers) return asked;

  return (
    <form onSubmit={send}>
      <fieldset className={styles.requests} disabled={busy}>
        {asked}
        <div className={styles.actions}>
          {onAnswer && (
            <button type="submit" className={button.primary}>
              {t(
                entries.some(([, request]) => request.mode === "form")
                  ? "chat.approval.send"
                  : "chat.approval.done",
              )}
            </button>
          )}
          {onDeny && (
            <button type="button" className={button.outline} onClick={onDeny}>
              {t("chat.approval.deny")}
            </button>
          )}
        </div>
      </fieldset>
    </form>
  );
}
