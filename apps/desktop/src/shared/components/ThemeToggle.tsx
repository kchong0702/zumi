import { Moon, Sun } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useThemeStore } from "@/shared/theme/themeStore";
import button from "./button.module.css";

export default function ThemeToggle() {
  const { t } = useTranslation();
  const { mode, setMode } = useThemeStore();
  const next = mode === "dark" ? "light" : "dark";
  const label = t(`theme.${next}`);
  return (
    <button
      type="button"
      className={button.icon}
      title={label}
      aria-label={label}
      onClick={() => setMode(next)}
    >
      {mode === "dark" ? <Sun /> : <Moon />}
    </button>
  );
}
