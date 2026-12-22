import type { ReactNode } from "react";
import styles from "./StateMessage.module.css";

export default function StateMessage({
  role,
  children,
}: {
  role?: "alert" | "status";
  children: ReactNode;
}) {
  return (
    <div role={role} className={styles.message}>
      {children}
    </div>
  );
}
