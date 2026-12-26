import { useTranslation } from "react-i18next";
import type { Topic } from "@/shared/api/topics";
import styles from "./LevelDot.module.css";

export default function LevelDot({ level }: { level: Topic["level"] }) {
  const { t } = useTranslation();
  const name = t(`notes.levels.${level}`);
  return (
    <span role="img" title={name} aria-label={name} className={styles[level]} />
  );
}
