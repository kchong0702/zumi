import { useTranslation } from "react-i18next";
import { shortDate } from "@/shared/lib/dates";
import type { Note, Source } from "../api/notes";
import { citedSources, sourceTitle } from "../lib/notes";
import styles from "./SourceList.module.css";
import SourceLinks from "./SourceLinks";

function SourceItem({ source }: { source: Source }) {
  const { t } = useTranslation();
  const { kind, author, licence, foundBy, fetchedAt, checkedAt } = source;
  const fetched = shortDate(fetchedAt);
  return (
    <li>
      {sourceTitle(source) ?? t("notes.yourFile")}
      <span className={styles.details}>
        {[
          t(`notes.kinds.${kind}`),
          author && t("notes.by", { author }),
          licence,
          checkedAt
            ? t("notes.fetchedAndChecked", {
                fetched,
                checked: shortDate(checkedAt),
              })
            : t("notes.fetched", { date: fetched }),
          foundBy === "user" && t("notes.addedByYou"),
        ]
          .filter(Boolean)
          .join(" · ")}
      </span>
      <SourceLinks source={source} />
    </li>
  );
}

export default function SourceList({ note }: { note: Note }) {
  const { t } = useTranslation();
  const cited = citedSources(note.citations);
  const ids = [
    ...cited,
    ...note.sources.map(({ id }) => id).filter((id) => !cited.includes(id)),
  ];
  if (ids.length === 0) return null;
  return (
    <section className={styles.sources}>
      <h2 className={styles.title}>{t("notes.sources")}</h2>
      <ol className={styles.list}>
        {ids.map((id) => {
          const source = note.sources.find((known) => known.id === id);
          return source ? (
            <SourceItem key={id} source={source} />
          ) : (
            <li key={id}>{t("notes.sourceMissing")}</li>
          );
        })}
      </ol>
    </section>
  );
}
