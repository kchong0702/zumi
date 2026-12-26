import * as Tabs from "@radix-ui/react-tabs";
import { useMutation } from "@tanstack/react-query";
import { ArrowRight, Search, X } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { KINDS } from "@/features/marketplace";
import { changeCapabilityMutationOptions } from "@/shared/api/preferences";
import button from "@/shared/components/button.module.css";
import Dialog from "@/shared/components/Dialog";
import StateMessage from "@/shared/components/StateMessage";
import toggle from "@/shared/components/switch.module.css";
import { cn } from "@/shared/lib/cn";
import { useCapabilities } from "../hooks/useCapabilities";
import type { Capability } from "../lib/capabilities";
import { useNavigationStore } from "../state/navigationStore";
import styles from "./CapabilitiesDialog.module.css";

const SECTIONS = ["core", ...KINDS] as const;

function CapabilityRow({ capability }: { capability: Capability }) {
  const { t } = useTranslation();
  const { mutate: change } = useMutation(changeCapabilityMutationOptions);
  const { id, name, description, whenOff, on, saveFailed } = capability;
  return (
    <li className={styles.row}>
      <div className={styles.text}>
        <div className={cn(styles.name, !on && styles.off)}>{name}</div>
        <p className={styles.description}>{on ? description : whenOff}</p>
        {saveFailed && (
          <p role="alert" className={styles.failure}>
            {t("capabilities.saveFailed")}
          </p>
        )}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={name}
        className={toggle.switch}
        onClick={() => change({ id, on: !on })}
      />
    </li>
  );
}

function Capabilities() {
  const { t } = useTranslation();
  const close = useNavigationStore((state) => state.close);
  const { capabilities, isLoading, isError, retry } = useCapabilities();
  const [tab, setTab] = useState("all");
  const [query, setQuery] = useState("");
  const wanted = query.trim().toLowerCase();
  const found = capabilities.filter(
    ({ kind, name, description }) =>
      (tab === "all" || tab === kind) &&
      `${name} ${description}`.toLowerCase().includes(wanted),
  );

  return (
    <Tabs.Root value={tab} onValueChange={setTab} className={styles.root}>
      <div className={styles.head}>
        <div>
          <h2 className={styles.title}>{t("capabilities.title")}</h2>
          <p className={styles.subtitle}>{t("capabilities.subtitle")}</p>
        </div>
        <button
          type="button"
          className={button.icon}
          aria-label={t("common.close")}
          onClick={close}
        >
          <X size={16} />
        </button>
      </div>
      <div className={styles.controls}>
        <Tabs.List className={styles.tabs} aria-label={t("capabilities.kind")}>
          {(["all", ...SECTIONS] as const).map((option) => (
            <Tabs.Trigger key={option} value={option} className={styles.tab}>
              {t(`capabilities.tabs.${option}`)}
            </Tabs.Trigger>
          ))}
        </Tabs.List>
        <div className={styles.search}>
          <Search size={14} />
          <input
            aria-label={t("capabilities.find")}
            placeholder={t("capabilities.findPlaceholder")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
      </div>
      <Tabs.Content value={tab} className={styles.list}>
        {SECTIONS.map((kind) => {
          const rows = found.filter((capability) => capability.kind === kind);
          return (
            rows.length > 0 && (
              <section key={kind}>
                <h3 className={styles.section}>
                  {t(`capabilities.tabs.${kind}`)}
                </h3>
                <ul className={styles.rows}>
                  {rows.map((capability) => (
                    <CapabilityRow
                      key={capability.id}
                      capability={capability}
                    />
                  ))}
                </ul>
              </section>
            )
          );
        })}
        {isLoading && (
          <StateMessage role="status">{t("common.loading")}</StateMessage>
        )}
        {isError && (
          <StateMessage role="alert">
            {t("capabilities.loadFailed")}
            <button type="button" className={button.outline} onClick={retry}>
              {t("common.retry")}
            </button>
          </StateMessage>
        )}
        {!isLoading && !isError && found.length === 0 && (
          <p className={styles.nothing}>
            {t(wanted ? "capabilities.nothing" : "capabilities.empty")}
          </p>
        )}
      </Tabs.Content>
      <div className={styles.foot}>
        {t("capabilities.more")}
        <Link to="/marketplace" className={button.quiet} onClick={close}>
          {t("capabilities.marketplace")}
          <ArrowRight size={14} />
        </Link>
      </div>
    </Tabs.Root>
  );
}

export default function CapabilitiesDialog() {
  const { t } = useTranslation();
  const { dialog, close } = useNavigationStore();
  return (
    <Dialog
      label={t("capabilities.title")}
      open={dialog === "capabilities"}
      onClose={close}
      className={styles.dialog}
    >
      <Capabilities />
    </Dialog>
  );
}
