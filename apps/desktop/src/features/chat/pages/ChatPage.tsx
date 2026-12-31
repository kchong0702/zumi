import { useTranslation } from "react-i18next";
import Conversation from "../components/Conversation";
import styles from "./ChatPage.module.css";

export default function ChatPage() {
  const { t } = useTranslation();
  return (
    <main className={styles.page}>
      <Conversation>
        <div className={styles.head}>
          <h1 className={styles.title}>{t("chat.title")}</h1>
        </div>
      </Conversation>
    </main>
  );
}
