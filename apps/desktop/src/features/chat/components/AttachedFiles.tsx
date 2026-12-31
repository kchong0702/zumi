import { CircleAlert, FileText, Image, LoaderCircle, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "@/shared/lib/cn";
import type { AttachedFile } from "../hooks/useAttachments";
import styles from "./AttachedFiles.module.css";

export default function AttachedFiles({
  files,
  onRemove,
}: {
  files: AttachedFile[];
  onRemove: (id: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <ul className={styles.files} aria-label={t("chat.attachments.label")}>
      {files.map(({ id, name, part, problem }) => (
        <li key={id} className={cn(styles.file, problem && styles.failed)}>
          {problem && <CircleAlert size={14} />}
          {!problem &&
            part &&
            (part.type === "image" ? (
              <Image size={14} />
            ) : (
              <FileText size={14} />
            ))}
          {!problem && !part && (
            <LoaderCircle size={14} className={styles.spinner} />
          )}
          <span className={styles.name}>{name}</span>
          {problem && (
            <span role="alert">
              {t(`chat.attachments.problems.${problem}`)}
            </span>
          )}
          {!problem && !part && (
            <span role="status" className="visually-hidden">
              {t("chat.attachments.uploading")}
            </span>
          )}
          <button
            type="button"
            className={styles.remove}
            aria-label={t("chat.attachments.remove", { name })}
            onClick={() => onRemove(id)}
          >
            <X size={12} />
          </button>
        </li>
      ))}
    </ul>
  );
}
