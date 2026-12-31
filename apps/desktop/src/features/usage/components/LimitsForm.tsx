import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router";
import button from "@/shared/components/button.module.css";
import { money, symbolOf } from "@/shared/lib/spend";
import { saveDailyLimitMutationOptions } from "../queries/limits";
import card from "./card.module.css";
import styles from "./LimitsForm.module.css";

export default function LimitsForm({
  saved,
  defaults,
  resetsAt,
}: {
  saved: number;
  defaults: { dailyLimit: number; currency: string } | undefined;
  resetsAt: string | undefined;
}) {
  const { t } = useTranslation();
  const { hash } = useLocation();
  const [typed, setTyped] = useState(() => saved.toFixed(2));
  const save = useMutation(saveDailyLimitMutationOptions);
  const changed = Number(typed) !== saved;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate(Number(typed));
  };

  return (
    <section className={card.card}>
      <h2 className={card.title}>{t("usage.limits.title")}</h2>
      <p className={styles.about}>
        {resetsAt
          ? t("usage.limits.about", { resetsAt })
          : t("usage.limits.aboutAnyReset")}
      </p>
      <form className={styles.form} onSubmit={submit}>
        <div className={styles.field}>
          <label htmlFor="dailyLimit" className={styles.name}>
            {t("usage.limits.dailyLimit")}
          </label>
          <div className={styles.amount}>
            {defaults && (
              <span aria-hidden="true" className={styles.symbol}>
                {symbolOf(defaults.currency)}
              </span>
            )}
            <input
              id="dailyLimit"
              type="number"
              min="0.01"
              step="0.01"
              required
              autoFocus={hash === "#limits"}
              aria-describedby={defaults && "dailyLimit-default"}
              value={typed}
              onChange={(event) => setTyped(event.target.value)}
            />
          </div>
          {defaults && (
            <span id="dailyLimit-default" className={styles.default}>
              {t("usage.limits.default", {
                limit: money(defaults.dailyLimit, defaults.currency),
              })}
            </span>
          )}
        </div>
        <div className={styles.actions}>
          {save.isError && (
            <span role="alert" className={styles.failure}>
              {t("usage.limits.saveFailed")}
            </span>
          )}
          <span role="status" className={styles.saved}>
            {save.isSuccess && !changed && t("usage.limits.saved")}
          </span>
          {defaults && (
            <button
              type="button"
              className={button.outline}
              onClick={() => setTyped(defaults.dailyLimit.toFixed(2))}
            >
              {t("usage.limits.reset")}
            </button>
          )}
          <button
            type="submit"
            className={button.primary}
            disabled={!changed || save.isPending}
          >
            {t("common.save")}
          </button>
        </div>
      </form>
    </section>
  );
}
