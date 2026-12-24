import type { ComponentProps } from "react";
import { useTranslation } from "react-i18next";
import remarkBreaks from "remark-breaks";
import { describeWhen } from "@/features/schedule";
import ExternalLink from "@/shared/components/ExternalLink";
import Markdown from "@/shared/components/Markdown";
import { cn } from "@/shared/lib/cn";
import { isWhen, type approvalFields } from "../lib/approvalFields";
import styles from "./ApprovalCard.module.css";

const plugins = [remarkBreaks];

const components: ComponentProps<typeof Markdown>["components"] = {
  a: ({ href, children }) =>
    href && href !== children ? (
      <>
        <ExternalLink href={href}>{children}</ExternalLink> ({href})
      </>
    ) : (
      children
    ),
  img: ({ src, alt }) => `${alt ?? ""} (${String(src)})`,
};

export default function ApprovalFields({
  fields,
  label,
}: {
  fields: ReturnType<typeof approvalFields>;
  label: (name: string) => string;
}) {
  const { t } = useTranslation();
  return (
    <>
      <dl className={styles.fields}>
        {fields
          .filter(({ long }) => !long)
          .map(({ name, value, before }) => (
            <div key={name} className={styles.field}>
              <dt>{label(name)}</dt>
              <dd>
                {before && (
                  <s
                    className={styles.before}
                    aria-label={t("chat.approval.was")}
                  >
                    {before}
                  </s>
                )}
                {isWhen(value)
                  ? describeWhen(t, value)
                  : value === "true"
                    ? t("chat.approval.yes")
                    : value || t("chat.approval.nothing")}
              </dd>
            </div>
          ))}
      </dl>
      {fields
        .filter(({ long }) => long)
        .map(({ name, value, before, markdown }) => (
          <div key={name}>
            {before && (
              <s
                className={cn(styles.body, styles.before)}
                aria-label={t("chat.approval.was")}
              >
                {before}
              </s>
            )}
            <div
              className={cn(styles.body, !markdown && styles.plain)}
              aria-label={label(name)}
            >
              {markdown ? (
                <Markdown remarkPlugins={plugins} components={components}>
                  {String(value)}
                </Markdown>
              ) : (
                String(value) || t("chat.approval.nothing")
              )}
            </div>
          </div>
        ))}
    </>
  );
}
