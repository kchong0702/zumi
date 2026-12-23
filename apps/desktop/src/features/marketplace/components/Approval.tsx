import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import type { MarketplaceItem } from "../api/marketplace";
import { approvalTitle } from "../lib/approvalTitle";
import styles from "./Approval.module.css";

export default function Approval({
  item,
  onCancel,
  onApprove,
}: {
  item: MarketplaceItem;
  onCancel: () => void;
  onApprove: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className={styles.approval}>
      <div>
        <h2 className={styles.title}>{approvalTitle(t, item)}</h2>
        <p className={styles.subtitle}>{t("marketplace.approval.subtitle")}</p>
      </div>
      <dl className={styles.permissions}>
        {item.permissions.map((permission, index) => (
          <div key={index} className={styles.permission}>
            <dt>{t(`marketplace.approval.kinds.${permission.kind}`)}</dt>
            <dd>{permission.text}</dd>
          </div>
        ))}
      </dl>
      <div className={styles.actions}>
        <button type="button" className={button.outline} onClick={onCancel}>
          {t("common.cancel")}
        </button>
        <button type="button" className={button.primary} onClick={onApprove}>
          {t("marketplace.approval.approve")}
        </button>
      </div>
    </div>
  );
}
