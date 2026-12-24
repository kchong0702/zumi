import { A2uiSurface } from "@a2ui/react";
import { MessageProcessor } from "@a2ui/web_core";
import { useLayoutEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { approvalDecision, type Approval } from "../api/approvals";
import { ApprovalState, useApprovalState } from "../hooks/useApprovals";
import { cardCatalog } from "../lib/cardCatalog";
import { decideApproval } from "../state/connection";
import styles from "./ApprovalCard.module.css";

export default function ApprovalSurface({ approval }: { approval: Approval }) {
  const { t } = useTranslation();
  const { id, threadId, card } = approval;
  const state = useApprovalState(approval);
  const [{ processor, surface }] = useState(() => {
    const processor = new MessageProcessor(
      [cardCatalog],
      ({ name, context }) => {
        const decision = approvalDecision.safeParse({ type: name, ...context });
        if (decision.success) decideApproval(threadId, id, decision.data);
      },
    );
    const errors = processor.processMessagesWithErrors(card ? [card] : []);
    const surface = processor.getSurface(id);
    const root = surface?.componentsModel.get("root");
    const known = root && cardCatalog.components.has(root.type);
    return {
      processor,
      surface: errors.length === 0 && known ? surface : undefined,
    };
  });

  useLayoutEffect(() => {
    if (!card) return;
    const { components = [], dataModel: value } = card.createSurface;
    processor.processMessagesWithErrors([
      { version: "1.0", updateDataModel: { surfaceId: id, value } },
      { version: "1.0", updateComponents: { surfaceId: id, components } },
    ]);
  }, [card, id, processor]);

  if (!surface)
    return <p className={styles.card}>{t("chat.approval.cannotShow")}</p>;

  return (
    <ApprovalState value={state}>
      <A2uiSurface surface={surface} />
    </ApprovalState>
  );
}
