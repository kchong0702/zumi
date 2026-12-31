import { FileText } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "@/shared/lib/cn";
import { filesOf, textOf, type ContentPart } from "../lib/attachments";
import styles from "./AttachedFiles.module.css";

export default function UserText({ content }: { content: ContentPart[] }) {
  const { t } = useTranslation();
  const text = textOf(content);
  const files = filesOf(content);
  return (
    <>
      {text && <div>{text}</div>}
      {files.length > 0 && (
        <ul
          className={cn(styles.files, text && styles.sent)}
          aria-label={t("chat.attachments.label")}
        >
          {attachments.map(({ name }, index) => (
            <li key={index} className={styles.file}>
              <FileText size={14} />
              <span className={styles.name}>{name}</span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
