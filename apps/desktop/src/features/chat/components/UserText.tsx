import { useTranslation } from "react-i18next";
import { cn } from "@/shared/lib/cn";
import { filesOf, textOf, type ContentPart } from "../lib/attachments";
import styles from "./AttachedFiles.module.css";
import SentFile from "./SentFile";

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
          {attachments.map((attachment, index) => (
            <SentFile key={index} attachment={attachment} />
          ))}
        </ul>
      )}
    </>
  );
}
