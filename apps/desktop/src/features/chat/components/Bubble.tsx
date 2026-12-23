import type { ReactNode } from "react";
import { cn } from "@/shared/lib/cn";
import { shortTime } from "@/shared/lib/dates";
import styles from "./Bubble.module.css";

export default function Bubble({
  from,
  at,
  chip,
  meta,
  children,
}: {
  from: "user" | "assistant";
  at: string | number;
  chip?: ReactNode;
  meta?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className={cn(styles.message, from === "user" && styles.user)}>
      <div className={styles.bubble}>{children}</div>
      <div className={styles.meta}>
        {chip}
        <time dateTime={new Date(at).toISOString()}>{shortTime(at)}</time>
        {meta}
      </div>
    </div>
  );
}
