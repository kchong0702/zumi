import { Outlet } from "react-router";
import { CapabilitiesDialog, CommandPalette } from "@/features/navigation";
import styles from "./AppShell.module.css";
import Header from "./Header";
import Rail from "./Rail";

export default function AppShell() {
  return (
    <div className={styles.shell}>
      <Rail />
      <div className={styles.main}>
        <Header />
        <div className={styles.content}>
          <Outlet />
        </div>
      </div>
      <CapabilitiesDialog />
      <CommandPalette />
    </div>
  );
}
