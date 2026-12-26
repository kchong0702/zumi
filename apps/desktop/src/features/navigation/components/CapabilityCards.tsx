import { ArrowRight } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import button from "@/shared/components/button.module.css";
import { useCapabilities } from "../hooks/useCapabilities";
import { useNavigationStore } from "../state/navigationStore";
import styles from "./CapabilityCards.module.css";

export default function CapabilityCards() {
  const { t } = useTranslation();
  const open = useNavigationStore((state) => state.open);
  const { capabilities, isLoading, isError, retry } = useCapabilities();
  const on = capabilities.filter((capability) => capability.on).slice(0, 4);

  return (
    <section className={styles.section}>
      <div className={styles.head}>
        <h2 className={styles.title}>{t("capabilities.title")}</h2>
        <button
          type="button"
          className={button.quiet}
          onClick={() => open("capabilities")}
        >
          {t("capabilities.all")}
          <ArrowRight size={14} />
        </button>
      </div>
      <div className={styles.cards}>
        {on.map(({ id, kind, name, description, path }) => {
          const card = (
            <>
              <span className={styles.top}>
                <span className={styles.name}>{name}</span>
                <span className={styles.tag}>
                  {t(`capabilities.tags.${kind}`)}
                </span>
              </span>
              <span className={styles.description}>{description}</span>
            </>
          );
          return path ? (
            <Link key={id} to={path} className={styles.card}>
              {card}
            </Link>
          ) : (
            <button
              key={id}
              type="button"
              className={styles.card}
              onClick={() => open("capabilities")}
            >
              {card}
            </button>
          );
        })}
      </div>
      {isError && (
        <p role="alert" className={styles.note}>
          {t("capabilities.loadFailed")}{" "}
          <button type="button" className={button.quiet} onClick={retry}>
            {t("common.retry")}
          </button>
        </p>
      )}
      {!isLoading && !isError && on.length === 0 && (
        <p className={styles.note}>{t("capabilities.noneOn")}</p>
      )}
    </section>
  );
}
