import { useMutation, useQuery } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import {
  alwaysAllowedQueryOptions,
  stopAlwaysAllowingMutationOptions,
} from "../queries/alwaysAllowed";
import styles from "./AlwaysAllowed.module.css";

export default function AlwaysAllowed() {
  const { t, i18n } = useTranslation();
  const { data, isError, refetch } = useQuery(alwaysAllowedQueryOptions);
  const stop = useMutation(stopAlwaysAllowingMutationOptions);
  const nameOf = (tool: string) => {
    const key = `marketplace.alwaysAllowed.actions.${tool}`;
    return i18n.exists(key)
      ? t(key as "marketplace.alwaysAllowed.actions.gmail_send_message")
      : tool.replaceAll("_", " ");
  };

  if (!isError && !data?.length) return null;
  return (
    <section>
      <h2 className={styles.title}>
        <ShieldCheck size={14} />
        {t("marketplace.alwaysAllowed.title")}
      </h2>
      {isError ? (
        <p role="alert" className={styles.failure}>
          {t("marketplace.alwaysAllowed.loadFailed")}{" "}
          <button
            type="button"
            className={button.quiet}
            onClick={() => void refetch()}
          >
            {t("common.retry")}
          </button>
        </p>
      ) : (
        <ul className={styles.list}>
          {data?.map((tool) => (
            <li key={tool} className={styles.row}>
              {nameOf(tool)}
              <button
                type="button"
                className={button.outline}
                disabled={stop.isPending}
                onClick={() => stop.mutate(tool)}
              >
                {t("marketplace.alwaysAllowed.stop")}
              </button>
            </li>
          ))}
        </ul>
      )}
      {stop.isError && (
        <p role="alert" className={styles.failure}>
          {t("marketplace.problems.failed")}
        </p>
      )}
    </section>
  );
}
