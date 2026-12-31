import { useMutation, useQuery } from "@tanstack/react-query";
import { Hand, ShieldCheck, ShieldOff, type LucideIcon } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  preferencesQueryOptions,
  type ApprovalMode,
} from "@/shared/api/preferences";
import { saveApprovalModeMutationOptions } from "../queries/approvals";
import styles from "./ApprovalModeSelect.module.css";
import MenuSelect from "./MenuSelect";

const ICONS: Record<ApprovalMode, LucideIcon> = {
  ask: Hand,
  auto: ShieldCheck,
  always_approve: ShieldOff,
};

const MODES = Object.keys(ICONS) as ApprovalMode[];

export default function ApprovalModeSelect({
  side,
}: {
  side: "top" | "bottom";
}) {
  const { t } = useTranslation();
  const { data } = useQuery(preferencesQueryOptions);
  const save = useMutation(saveApprovalModeMutationOptions);
  if (!data) return null;
  return (
    <>
      <MenuSelect
        heading={t("chat.approval.mode")}
        value={save.isPending ? save.variables : data.approvals}
        options={MODES.map((value) => ({
          value,
          icon: ICONS[value],
          name: t(`chat.approval.modes.${value}.name`),
          description: t(`chat.approval.modes.${value}.description`),
        }))}
        side={side}
        align="start"
        onChange={(mode) => save.mutate(mode)}
      />
      {save.isError && (
        <span role="alert" className={styles.failure}>
          {t("chat.approval.modeFailed")}
        </span>
      )}
    </>
  );
}
