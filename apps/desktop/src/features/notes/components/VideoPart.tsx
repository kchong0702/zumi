import { Play } from "lucide-react";
import { useContext } from "react";
import { useTranslation } from "react-i18next";
import ExternalLink from "@/shared/components/ExternalLink";
import { NoteContext } from "../lib/noteContext";
import styles from "./VideoPart.module.css";

function clock(seconds: number) {
  const pad = (part: number) => String(part).padStart(2, "0");
  const hours = Math.floor(seconds / 3_600);
  const minutes = Math.floor(seconds / 60) % 60;
  return `${hours ? `${hours}:${pad(minutes)}` : minutes}:${pad(seconds % 60)}`;
}

export default function VideoPart({ src }: { src: string }) {
  const { t } = useTranslation();
  const note = useContext(NoteContext);
  const { pathname, searchParams } = new URL(src);
  const video = pathname.replace("/embed/", "");
  const start = Number(searchParams.get("start"));
  const end = searchParams.get("end");
  return (
    <ExternalLink
      href={`https://www.youtube.com/watch?v=${video}&t=${start}s`}
      className={styles.card}
    >
      <span className={styles.play}>
        <Play size={14} />
      </span>
      <span>
        <span className={styles.title}>
          {note?.sources.find(({ address }) => address.includes(video))
            ?.title ?? t("notes.video")}
        </span>
        <span className={styles.part}>
          {end
            ? t("notes.videoPart", {
                start: clock(start),
                end: clock(Number(end)),
              })
            : t("notes.videoFrom", { start: clock(start) })}
        </span>
      </span>
    </ExternalLink>
  );
}
