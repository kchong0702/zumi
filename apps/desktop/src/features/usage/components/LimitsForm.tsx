import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router";
import button from "@/shared/components/button.module.css";
import { money, symbolOf } from "@/shared/lib/spend";
import { saveLimitsMutationOptions, type Limits } from "../queries/limits";
import card from "./card.module.css";
import styles from "./LimitsForm.module.css";

const LIMITS = ["runLimit", "dailyLimit"] as const;

const asTyped = ({ runLimit, dailyLimit }: Limits) => ({
  runLimit: runLimit.toFixed(2),
  dailyLimit: dailyLimit.toFixed(2),
});

export default function LimitsForm({
  saved,
  defaults,
  resetsAt,
}: {
  saved: Limits;
  defaults: (Limits & { currency: string }) | undefined;
  resetsAt: string | undefined;
}) {
  const { t } = useTranslation();
  const { hash } = useLocation();
  const [typed, setTyped] = useState(() => asTyped(saved));
  const save = useMutation(saveLimitsMutationOptions);
  const limits = {
    runLimit: Number(typed.runLimit),
    dailyLimit: Number(typed.dailyLimit),
  };
  const changed = LIMITS.some((limit) => limits[limit] !== saved[limit]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate(limits);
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
        {LIMITS.map((limit) => (
          <div key={limit} className={styles.field}>
            <label htmlFor={limit} className={styles.name}>
              {t(`usage.limits.${limit}`)}
            </label>
            <div className={styles.amount}>
              {defaults && (
                <span aria-hidden="true" className={styles.symbol}>
                  {symbolOf(defaults.currency)}
                </span>
              )}
              <input
                id={limit}
                type="number"
                min="0.01"
                step="0.01"
                required
                autoFocus={limit === "dailyLimit" && hash === "#limits"}
                aria-describedby={defaults && `${limit}-default`}
                value={typed[limit]}
                onChange={(event) =>
                  setTyped({ ...typed, [limit]: event.target.value })
                }
              />
            </div>
            {defaults && (
              <span id={`${limit}-default`} className={styles.default}>
                {t("usage.limits.default", {
                  limit: money(defaults[limit], defaults.currency),
                })}
              </span>
            )}
          </div>
        ))}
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
              onClick={() => setTyped(asTyped(defaults))}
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
