import { Square } from "lucide-react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { useChatStore, type Run } from "../state/chatStore";
import { cancelRun } from "../state/connection";
import styles from "./RunStatus.module.css";

export default function RunStatus({
  running,
  sending,
}: {
  running?: Run;
  sending: boolean;
}) {
  const { t } = useTranslation();
  const connection = useChatStore((state) => state.connection);
  const connected = connection === "connected";

  const text = () => {
    if (connection === "reconnecting") return t("chat.reconnecting");
    if (running?.reconnecting) return t("chat.resuming");
    if (running) return t("chat.working");
    return sending && !connected ? t("chat.connecting") : null;
  };

  return (
    <div className={styles.row}>
      <span role="status">{text()}</span>
      {running && (
        <button
          type="button"
          className={button.outline}
          disabled={!connected}
          onClick={() => cancelRun(running.id)}
        >
          <Square size={12} />
          {t("chat.stop")}
        </button>
      )}
    </div>
  );
}
