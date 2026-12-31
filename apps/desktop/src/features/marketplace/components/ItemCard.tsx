import { Download } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import Dialog from "@/shared/components/Dialog";
import type { MarketplaceItem } from "../api/marketplace";
import { useItemChange } from "../hooks/useItemChange";
import { approvalTitle } from "../lib/approvalTitle";
import { problemOf } from "../lib/problem";
import Approval from "./Approval";
import styles from "./ItemCard.module.css";

export default function ItemCard({ item }: { item: MarketplaceItem }) {
  const { t } = useTranslation();
  const [asked, setAsked] = useState<MarketplaceItem | null>(null);
  const { approve, remove, cancel, isInBrowser, isPending, error } =
    useItemChange(item.id);
  const { kind, name, status, tools } = item;
  const isOn = status === "active" || status === "update_available";
  const problem = problemOf(error);

  return (
    <article className={styles.card}>
      <div>
        <div className={styles.head}>
          <p className={styles.meta}>
            {(kind === "skill"
              ? [
                  item.category,
                  t("marketplace.version", { version: item.version }),
                  item.publisher,
                ]
              : [
                  item.transport,
                  item.publisher,
                  t("marketplace.toolCount", { count: tools.length }),
                ]
            )
              .filter(Boolean)
              .join(" · ")}
          </p>
          {status === "update_available" && (
            <span className={styles.notice}>
              {t("marketplace.updateAvailable")}
            </span>
          )}
          {status === "reconnect_needed" && (
            <span className={styles.notice}>
              {t("marketplace.reconnectNeeded")}
            </span>
          )}
        </div>
        <h3 className={styles.name}>{name}</h3>
        <p className={styles.description}>{item.description}</p>
        {(item.instruction ?? item.url) && (
          <p className={styles.mono}>{item.instruction ?? item.url}</p>
        )}
        {tools.length > 0 && (
          <p className={styles.detail} title={tools.join(" · ")}>
            {t("marketplace.tools", { tools: tools.join(" · ") })}
          </p>
        )}
        {item.account && (
          <p className={styles.detail}>
            {t("marketplace.account", { account: item.account })}
          </p>
        )}
      </div>
      <div className={styles.foot}>
        {isPending ? (
          <>
            <span role="status" className={styles.note}>
              {t(isInBrowser ? "marketplace.waiting" : "marketplace.working")}
            </span>
            {isInBrowser && (
              <button
                type="button"
                className={button.outline}
                onClick={() => cancel()}
              >
                {t("common.cancel")}
              </button>
            )}
          </>
        ) : (
          <>
            {status === "built_in" && (
              <span className={styles.on}>{t("marketplace.builtIn")}</span>
            )}
            {status === "not_set_up" && (
              <span className={styles.note}>{t("marketplace.notSetUp")}</span>
            )}
            {isOn && (
              <span className={styles.on}>{t(`marketplace.on.${kind}`)}</span>
            )}
            {status === "available" && (
              <button
                type="button"
                className={button.primary}
                onClick={() => setAsked(item)}
              >
                <Download size={14} />
                {t(`marketplace.add.${kind}`)}
              </button>
            )}
            {status === "reconnect_needed" && (
              <button
                type="button"
                className={button.primary}
                onClick={() => setAsked(item)}
              >
                {t("marketplace.reconnect")}
              </button>
            )}
            {(isOn || status === "reconnect_needed") && (
              <span className={styles.actions}>
                <button
                  type="button"
                  className={button.quiet}
                  onClick={() => remove()}
                >
                  {t(`marketplace.remove.${kind}`)}
                </button>
                {status === "update_available" && (
                  <button
                    type="button"
                    className={button.primary}
                    onClick={() => setAsked(item)}
                  >
                    {t("marketplace.update")}
                  </button>
                )}
              </span>
            )}
          </>
        )}
        {problem && (
          <p role="alert" className={styles.error}>
            {t(`marketplace.problems.${problem}`, {
              name,
              provider: item.provider?.name ?? name,
            })}
          </p>
        )}
      </div>
      <Dialog
        label={approvalTitle(t, asked ?? item)}
        open={asked !== null}
        onClose={() => setAsked(null)}
        className={styles.dialog}
      >
        {asked && (
          <Approval
            item={asked}
            onCancel={() => setAsked(null)}
            onApprove={() => {
              setAsked(null);
              approve(asked);
            }}
          />
        )}
      </Dialog>
    </article>
  );
}
