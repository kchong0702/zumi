import { MessageSquare } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router";
import { AskBox } from "@/features/chat";
import { CommandsButton } from "@/features/navigation";
import { RecentNotes } from "@/features/notes";
import Backdrop from "@/shared/components/Backdrop";
import button from "@/shared/components/button.module.css";
import styles from "./HomePage.module.css";

function partOfDay(hour: number) {
  if (hour < 12) return "morning";
  return hour < 18 ? "afternoon" : "evening";
}

export default function HomePage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [hour] = useState(() => new Date().getHours());
  return (
    <main className={styles.page}>
      <div className={styles.column}>
        <Backdrop />
        <section className={styles.hero}>
          <p className={styles.kicker}>{t("home.kicker")}</p>
          <h1 className={styles.greeting}>
            {t(`home.greeting.${partOfDay(hour)}`)}
          </h1>
          <AskBox variant="home" onSent={() => void navigate("/chat")} />
          <div className={styles.links}>
            <Link to="/chat" className={button.quiet}>
              <MessageSquare size={14} />
              {t("home.generalChat")}
            </Link>
            <CommandsButton className={button.quiet} />
          </div>
        </section>
        <RecentNotes />
      </div>
    </main>
  );
}
