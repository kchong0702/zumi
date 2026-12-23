import { useTranslation } from "react-i18next";
import ExternalLink from "@/shared/components/ExternalLink";
import { isWebAddress } from "@/shared/lib/isWebAddress";
import type { Source } from "../api/notes";
import { useOpenSavedCopy } from "../hooks/useNotes";
import styles from "./SourceLinks.module.css";

export default function SourceLinks({
  source,
}: {
  source: Pick<Source, "address" | "fileId">;
}) {
  const { t } = useTranslation();
  const openSavedCopy = useOpenSavedCopy();
  const { address, fileId } = source;
  return (
    <span className={styles.links}>
      {isWebAddress(address) && (
        <ExternalLink href={address} className={styles.link}>
          {t("notes.openSource")}
        </ExternalLink>
      )}
      {fileId && (
        <button
          type="button"
          className={styles.link}
          disabled={openSavedCopy.isPending}
          onClick={() => openSavedCopy.mutate(fileId)}
        >
          {t("notes.openSavedCopy")}
        </button>
      )}
      {openSavedCopy.isError && (
        <span role="alert" className={styles.error}>
          {t("notes.savedCopyFailed")}
        </span>
      )}
    </span>
  );
}
