import { useTranslation } from "react-i18next";
import { cn } from "@/shared/lib/cn";
import { splitAttachments } from "../lib/attachments";
import styles from "./AttachedFiles.module.css";
import SentFile from "./SentFile";

export default function UserText({ children }: { children: string }) {
  const { t } = useTranslation();
  const { text, attachments } = splitAttachments(children);
  return (
    <>
      {text && <div>{text}</div>}
      {attachments.length > 0 && (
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
