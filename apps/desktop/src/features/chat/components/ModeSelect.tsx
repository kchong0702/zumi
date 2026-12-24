import {
  MessageCircle,
  Search,
  Telescope,
  type LucideIcon,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type { Mode } from "../api/socket";
import { useChatStore } from "../state/chatStore";
import MenuSelect from "./MenuSelect";

const ICONS: Record<Mode, LucideIcon> = {
  normal: MessageCircle,
  research: Search,
  deep_research: Telescope,
};

const MODES = Object.keys(ICONS) as Mode[];

export default function ModeSelect({ side }: { side: "top" | "bottom" }) {
  const { t } = useTranslation();
  const mode = useChatStore((state) => state.mode);
  const setMode = useChatStore((state) => state.setMode);
  return (
    <MenuSelect
      heading={t("chat.mode")}
      value={mode}
      options={MODES.map((value) => ({
        value,
        icon: ICONS[value],
        name: t(`chat.modes.${value}.name`),
        description: t(`chat.modes.${value}.description`),
      }))}
      side={side}
      align="end"
      onChange={setMode}
    />
  );
}
