import { ArrowUpRight, Pin, Search, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import button from "@/shared/components/button.module.css";
import Dialog from "@/shared/components/Dialog";
import { cn } from "@/shared/lib/cn";
import {
  capabilities,
  type Capability,
  type Category,
} from "../lib/capabilities";
import { useNavigationStore } from "../state/navigationStore";
import { usePinStore } from "../state/pinStore";
import styles from "./CapabilitiesDialog.module.css";

const tabs: ("all" | Category)[] = [
  "all",
  ...new Set(capabilities.map(({ category }) => category)),
];

function CapabilityCard({ capability }: { capability: Capability }) {
  const { t } = useTranslation();
  const close = useNavigationStore((state) => state.close);
  const { pinned, togglePin } = usePinStore();
  const isPinned = pinned.includes(capability.key);
  const pinLabel = t(isPinned ? "navigation.unpin" : "navigation.pin");
  const features = t(`capabilities.${capability.key}.features`, {
    returnObjects: true,
  });
  return (
    <article className={styles.card}>
      <div>
        <div className={styles.cardHead}>
          <div>
            <p className={styles.meta}>
              {t(`navigation.categories.${capability.category}`)} ·{" "}
              {t("navigation.features", { count: features.length })}
            </p>
            <h3 className={styles.name}>
              {t(`capabilities.${capability.key}.name`)}
            </h3>
          </div>
          <button
            type="button"
            className={cn(styles.pin, isPinned && styles.pinned)}
            title={pinLabel}
            aria-label={pinLabel}
            aria-pressed={isPinned}
            onClick={() => togglePin(capability.key)}
          >
            <Pin size={14} />
          </button>
        </div>
        <p className={styles.description}>
          {t(`capabilities.${capability.key}.description`)}
        </p>
        <ul className={styles.features}>
          {features.map((feature) => (
            <li key={feature.name} className={styles.feature}>
              <span className={styles.featureName}>
                <Sparkles size={12} />
                {feature.name}
              </span>
              <span className={styles.featureWhat}>{feature.what}</span>
            </li>
          ))}
        </ul>
      </div>
      <Link
        to={capability.path}
        className={cn(button.primary, styles.launch)}
        onClick={close}
      >
        {t("navigation.launch")}
        <ArrowUpRight size={14} />
      </Link>
    </article>
  );
}

function Capabilities() {
  const { t } = useTranslation();
  const close = useNavigationStore((state) => state.close);
  const [tab, setTab] = useState<(typeof tabs)[number]>("all");
  const [query, setQuery] = useState("");

  const found = capabilities.filter(
    ({ key, category }) =>
      (tab === "all" || tab === category) &&
      [
        t(`capabilities.${key}.name`),
        t(`capabilities.${key}.description`),
        ...t(`capabilities.${key}.features`, { returnObjects: true }).map(
          (feature) => feature.name,
        ),
      ]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );

  return (
    <>
      <div className={styles.head}>
        <div>
          <h2 className={styles.title}>{t("navigation.capabilities")}</h2>
          <p className={styles.subtitle}>
            {t("navigation.capabilitiesSubtitle")}
          </p>
        </div>
        <div className={styles.search}>
          <Search size={14} />
          <input
            aria-label={t("navigation.find")}
            placeholder={t("navigation.findPlaceholder")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <button
            type="button"
            className={button.icon}
            aria-label={t("common.close")}
            onClick={close}
          >
            <X />
          </button>
        </div>
      </div>
      <div className={styles.tabs}>
        {tabs.map((option) => (
          <button
            key={option}
            type="button"
            className={cn(styles.tab, tab === option && styles.selected)}
            aria-pressed={tab === option}
            onClick={() => setTab(option)}
          >
            {t(`navigation.categories.${option}`)}
          </button>
        ))}
      </div>
      <div className={styles.cards}>
        {found.map((capability) => (
          <CapabilityCard key={capability.key} capability={capability} />
        ))}
        {found.length === 0 && (
          <p className={styles.nothing}>{t("navigation.nothing")}</p>
        )}
      </div>
    </>
  );
}

export default function CapabilitiesDialog() {
  const { t } = useTranslation();
  const { dialog, close } = useNavigationStore();
  return (
    <Dialog
      label={t("navigation.capabilities")}
      open={dialog === "capabilities"}
      onClose={close}
    >
      <Capabilities />
    </Dialog>
  );
}
