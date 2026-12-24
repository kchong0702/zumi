import * as Tabs from "@radix-ui/react-tabs";
import { useQuery } from "@tanstack/react-query";
import { Plug, Search, Sparkles } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import StateMessage from "@/shared/components/StateMessage";
import { KINDS, type MarketplaceItem } from "../api/marketplace";
import AlwaysAllowed from "../components/AlwaysAllowed";
import ItemCard from "../components/ItemCard";
import { itemsQueryOptions } from "../queries/marketplace";
import styles from "./MarketplacePage.module.css";

function Items({ items }: { items: MarketplaceItem[] }) {
  const { t } = useTranslation();
  const [tab, setTab] = useState("all");
  const [query, setQuery] = useState("");
  const wanted = query.trim();
  const found = items.filter(
    ({ kind, name, description }) =>
      (tab === "all" || tab === kind) &&
      `${name} ${description}`.toLowerCase().includes(wanted.toLowerCase()),
  );

  return (
    <Tabs.Root value={tab} onValueChange={setTab} className={styles.items}>
      <div className={styles.controls}>
        <Tabs.List className={styles.tabs} aria-label={t("marketplace.kind")}>
          <Tabs.Trigger value="all" className={styles.tab}>
            {t("marketplace.tabs.all")}
          </Tabs.Trigger>
          {KINDS.map((kind) => (
            <Tabs.Trigger key={kind} value={kind} className={styles.tab}>
              {t(`marketplace.tabs.${kind}`, {
                total: items.filter((item) => item.kind === kind).length,
              })}
            </Tabs.Trigger>
          ))}
        </Tabs.List>
        <div className={styles.filter}>
          <Search size={14} />
          <input
            aria-label={t("marketplace.filter")}
            placeholder={t("marketplace.filterPlaceholder")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
      </div>
      <Tabs.Content value={tab} className={styles.items}>
        {KINDS.map((kind) => {
          const cards = found.filter((item) => item.kind === kind);
          return (
            cards.length > 0 && (
              <section key={kind}>
                <h2 className={styles.section}>
                  {kind === "skill" ? (
                    <Sparkles size={14} />
                  ) : (
                    <Plug size={14} />
                  )}
                  {t(`marketplace.sections.${kind}`)}
                </h2>
                <div className={styles.cards}>
                  {cards.map((item) => (
                    <ItemCard key={item.id} item={item} />
                  ))}
                </div>
              </section>
            )
          );
        })}
        {found.length === 0 && (
          <p className={styles.nothing}>
            {wanted
              ? t("marketplace.nothing", { query: wanted })
              : t("marketplace.empty")}
          </p>
        )}
      </Tabs.Content>
    </Tabs.Root>
  );
}

export default function MarketplacePage() {
  const { t } = useTranslation();
  const { data, isError, refetch } = useQuery(itemsQueryOptions);
  return (
    <main className={styles.page}>
      <div className={styles.column}>
        <header className={styles.header}>
          <h1 className={styles.title}>{t("marketplace.title")}</h1>
          <p className={styles.subtitle}>{t("marketplace.subtitle")}</p>
        </header>
        {isError && (
          <StateMessage role="alert">
            {t("marketplace.loadFailed")}
            <button
              type="button"
              className={button.outline}
              onClick={() => void refetch()}
            >
              {t("common.retry")}
            </button>
          </StateMessage>
        )}
        {!data && !isError && (
          <StateMessage role="status">{t("common.loading")}</StateMessage>
        )}
        {data && <Items items={data} />}
        <AlwaysAllowed />
      </div>
    </main>
  );
}
