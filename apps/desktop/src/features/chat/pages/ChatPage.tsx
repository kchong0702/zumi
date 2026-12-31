import { useTranslation } from "react-i18next";
import StateMessage from "@/shared/components/StateMessage";

export default function ChatPage() {
  const { t } = useTranslation();
  return <StateMessage>{t("chat.notReady")}</StateMessage>;
}
