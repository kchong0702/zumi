import type { I18n } from "@/i18n";
import type { KcContext } from "@/login/KcContext";

export function appName(kcContext: KcContext, i18n: I18n) {
  return i18n.advancedMsgStr(
    kcContext.client?.name ||
      kcContext.realm.displayName ||
      kcContext.realm.name,
  );
}
