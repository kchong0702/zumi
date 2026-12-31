import { FileText, Image, Trash2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import { cn } from "@/shared/lib/cn";
import { useFileElement } from "@/shared/lib/useFileElement";
import { useDeleteUpload, useUpload } from "../hooks/useUploads";
import type { FilePart } from "../lib/attachments";
import styles from "./AttachedFiles.module.css";

function Picture({ file, name }: { file: Blob; name: string }) {
  return (
    <img ref={useFileElement(file)} alt={name} className={styles.picture} />
  );
}

export default function SentFile({ part }: { part: FilePart }) {
  const { t } = useTranslation();
  const [asking, setAsking] = useState(false);
  const { data: file } = useUpload(part);
  const remove = useDeleteUpload();
  const name = part.metadata.filename;
  const picture = part.type === "image";
  const deleted = file === null;
  const Icon = picture ? Image : FileText;

  return (
    <li className={styles.sentFile}>
      {picture && file && <Picture file={file} name={name} />}
      <div className={cn(styles.file, deleted && styles.deleted)}>
        <Icon size={14} />
        <span className={styles.name}>{name}</span>
        {deleted ? (
          <span>{t("chat.attachments.deleted")}</span>
        ) : (
          <button
            type="button"
            className={styles.remove}
            aria-label={t("chat.attachments.delete", { name })}
            title={t("chat.attachments.delete", { name })}
            onClick={() => setAsking(true)}
          >
            <Trash2 size={12} />
          </button>
        )}
      </div>
      {asking && !deleted && (
        <div className={styles.confirm}>
          <span>{t("chat.attachments.deleteQuestion", { name })}</span>
          <button
            type="button"
            className={button.primary}
            disabled={remove.isPending}
            onClick={() =>
              remove.mutate(part.source.value, {
                onSuccess: () => setAsking(false),
              })
            }
          >
            {t("chat.delete")}
          </button>
          <button
            type="button"
            className={button.outline}
            onClick={() => setAsking(false)}
          >
            {t("common.cancel")}
          </button>
          {remove.isError && (
            <p role="alert" className={styles.error}>
              {t("chat.attachments.deleteFailed")}
            </p>
          )}
        </div>
      )}
    </li>
  );
}
