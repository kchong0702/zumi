import { useContext } from "react";
import { useTranslation } from "react-i18next";
import type { Visual } from "../api/notes";
import { useFileElement } from "@/shared/lib/useFileElement";
import { useFile } from "../hooks/useNotes";
import { NoteContext } from "../lib/noteContext";
import styles from "./Picture.module.css";

function FileView({ file, alt }: { file: Blob; alt: string }) {
  const element = useFileElement(file);
  return file.type.startsWith("video/") ? (
    <video
      ref={element}
      aria-label={alt}
      controls
      loop
      muted
      className={styles.picture}
    />
  ) : (
    <img ref={element} alt={alt} className={styles.picture} />
  );
}

function VisualView({ visual }: { visual: Visual }) {
  const { t } = useTranslation();
  const note = useContext(NoteContext);
  const { data: file, isError } = useFile(visual.path);
  if (file)
    return (
      <FileView
        file={file}
        alt={
          note?.sources.find(({ id }) => id === visual.sourceId)?.title ??
          visual.target
        }
      />
    );
  return (
    <span className={styles.message}>
      {isError
        ? t("notes.pictureFailed", { name: visual.target })
        : t("common.loading")}
    </span>
  );
}

export default function Picture({ target }: { target: string }) {
  const { t } = useTranslation();
  const visual = useContext(NoteContext)?.visuals.find(
    (shown) => shown.target === target,
  );
  return visual ? (
    <VisualView visual={visual} />
  ) : (
    <span className={styles.message}>
      {t("notes.pictureMissing", { name: target })}
    </span>
  );
}
