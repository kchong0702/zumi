import type { TFunction } from "i18next";
import type { MarketplaceItem } from "../api/marketplace";

export function approvalTitle(
  t: TFunction,
  { kind, name, status }: MarketplaceItem,
) {
  if (status === "update_available")
    return t("marketplace.approval.title.update", { name });
  return t(`marketplace.approval.title.${kind}`, { name });
}
