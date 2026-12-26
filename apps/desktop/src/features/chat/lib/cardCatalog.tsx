import { createComponentImplementation } from "@a2ui/react";
import { Catalog } from "@a2ui/web_core";
import { CommonSchemas } from "@a2ui/web_core/v1_0";
import { z } from "zod";
import { CARD_CATALOG_ID } from "../api/approvals";
import ApprovalCard from "../components/ApprovalCard";

const { Action, DynamicString, DynamicValue } = CommonSchemas;

const approvalCard = createComponentImplementation(
  {
    name: "ApprovalCard",
    schema: z.object({
      tool: DynamicString,
      args: DynamicValue,
      target: DynamicValue,
      reason: DynamicValue,
      question: DynamicValue,
      status: DynamicString,
      choices: z
        .array(
          z.object({
            label: z.string(),
            kind: z.enum(["once", "always", "deny"]),
            choose: Action,
          }),
        )
        .optional(),
      allow: Action.optional(),
      alwaysAllow: Action.optional(),
      edited: DynamicValue.optional(),
      edit: Action.optional(),
      deny: Action.optional(),
    }),
  },
  ({ props }) => {
    const { edit, setEdited } = props;
    return (
      <ApprovalCard
        tool={props.tool}
        args={props.args}
        target={props.target ?? null}
        reason={props.reason ?? null}
        question={props.question ?? null}
        status={props.status}
        choices={props.choices}
        onAllow={props.allow}
        onAlwaysAllow={props.alwaysAllow}
        onEdit={
          edit &&
          ((args) => {
            setEdited(args);
            edit();
          })
        }
        onDeny={props.deny}
      />
    );
  },
);

export const cardCatalog = new Catalog(
  CARD_CATALOG_ID,
  "1.0",
  [approvalCard],
  [],
);
