import * as Popover from "@radix-ui/react-popover";
import { useContext } from "react";
import { useTranslation } from "react-i18next";
import { NoteContext } from "../lib/noteContext";
import { citedSources, sourceTitle } from "../lib/notes";
import styles from "./CitationButton.module.css";
import SourceLinks from "./SourceLinks";

export default function CitationButton({ marker }: { marker: string }) {
  const { t } = useTranslation();
  const note = useContext(NoteContext);
  const citation = note?.citations.find((cited) => cited.marker === marker);
  if (!note || !citation) return marker;
  const number = citedSources(note.citations).indexOf(citation.sourceId) + 1;
  const source = note.sources.find(({ id }) => id === citation.sourceId);
  return (
    <Popover.Root>
      <Popover.Trigger
        className={styles.number}
        aria-label={t("notes.source", { number })}
      >
        {number}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          className={styles.panel}
          sideOffset={6}
          collisionPadding={16}
          aria-label={t("notes.source", { number })}
        >
          {citation.quote !== undefined && (
            <p className={styles.quote}>
              {citation.quote?.trim() || t("notes.quoteMissing")}
            </p>
          )}
          {citation.machineRead && <p>{t("notes.machineRead")}</p>}
          <p>
            {source
              ? (sourceTitle(source) ?? t("notes.yourFile"))
              : t("notes.sourceMissing")}
          </p>
          {source && <SourceLinks source={source} />}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
