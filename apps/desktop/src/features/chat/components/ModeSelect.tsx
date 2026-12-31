import * as Select from "@radix-ui/react-select";
import { ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { Mode } from "../api/socket";
import { useChatStore } from "../state/chatStore";
import styles from "./ModeSelect.module.css";

const MODES: Mode[] = ["normal", "research", "deep_research"];

export default function ModeSelect({ side }: { side: "top" | "bottom" }) {
  const { t } = useTranslation();
  const mode = useChatStore((state) => state.mode);
  const setMode = useChatStore((state) => state.setMode);
  return (
    <Select.Root value={mode} onValueChange={setMode}>
      <Select.Trigger className={styles.trigger} aria-label={t("chat.mode")}>
        <Select.Value />
        <ChevronDown size={14} />
      </Select.Trigger>
      <Select.Portal>
        <Select.Content
          className={styles.menu}
          position="popper"
          side={side}
          align="end"
          sideOffset={10}
        >
          <Select.Viewport>
            {MODES.map((value) => (
              <Select.Item key={value} value={value} className={styles.option}>
                <span className={styles.name}>
                  <Select.ItemText>
                    {t(`chat.modes.${value}.name`)}
                  </Select.ItemText>
                </span>
                <span className={styles.description}>
                  {t(`chat.modes.${value}.description`)}
                </span>
              </Select.Item>
            ))}
          </Select.Viewport>
        </Select.Content>
      </Select.Portal>
    </Select.Root>
  );
}
