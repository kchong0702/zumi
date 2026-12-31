import { useTranslation } from "react-i18next";
import { textOf } from "@/features/chat";
import { ResearchOff, useResearchOn } from "@/features/navigation";
import { RecentNotes } from "@/features/notes";
import Backdrop from "@/shared/components/Backdrop";
import button from "@/shared/components/button.module.css";
import LimitBanner from "@/shared/components/LimitBanner";
import ResearchForm from "../components/ResearchForm";
import ResearchRow from "../components/ResearchRow";
import { useDeepResearch } from "../hooks/useDeepResearch";
import styles from "./ResearchPage.module.css";

export default function ResearchPage() {
  const { t } = useTranslation();
  const researchOn = useResearchOn();
  const { starting, listed, stopped, isError, refetch } = useDeepResearch();
  return (
    <main className={styles.page}>
      <div className={styles.column}>
        <Backdrop />
        <section className={styles.ask}>
          <h1 className={styles.title}>{t("research.title")}</h1>
          {researchOn ? (
            <>
              <LimitBanner />
              <ResearchForm />
            </>
          ) : (
            <ResearchOff />
          )}
        </section>
        {isError && (
          <div role="alert" className={styles.error}>
            {t("research.loadFailed")}
            <button
              type="button"
              className={button.outline}
              onClick={() => void refetch()}
            >
              {t("common.retry")}
            </button>
          </div>
        )}
        {stopped && (
          <p role="alert" className={styles.error}>
            {t("research.stopped")}
          </p>
        )}
        {starting.length + listed.length > 0 && (
          <section className={styles.progress}>
            <div className={styles.head}>
              <h2 className={styles.subtitle}>{t("research.inProgress")}</h2>
              <span className={styles.note}>{t("research.reports")}</span>
            </div>
            <ul className={styles.rows}>
              {starting.map(({ id, content }) => (
                <li key={id} className={styles.starting}>
                  {textOf(content)}
                  <span role="status">{t("research.starting")}</span>
                </li>
              ))}
              {listed.map((research) => (
                <ResearchRow key={research.threadId} research={research} />
              ))}
            </ul>
          </section>
        )}
        <RecentNotes />
      </div>
    </main>
  );
}
