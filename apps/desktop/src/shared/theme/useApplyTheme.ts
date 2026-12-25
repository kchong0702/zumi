import { getCurrentWindow } from "@tauri-apps/api/window";
import { useEffect } from "react";
import { useThemeStore } from "./themeStore";

export function useApplyTheme() {
  const mode = useThemeStore((state) => state.mode);
  useEffect(() => {
    document.documentElement.dataset.theme = mode;
    void getCurrentWindow().setTheme(mode);
  }, [mode]);
}
