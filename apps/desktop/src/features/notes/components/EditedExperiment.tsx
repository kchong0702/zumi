import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { useExperiment } from "@/features/experiments";
import styles from "./EditedExperiment.module.css";

export default function EditedExperiment({ name }: { name: string }) {
  const { t } = useTranslation();
  const { data: experiment } = useExperiment(name);
  if (!experiment?.edited) return null;
  return (
    <Link to={`/experiments/${name}`} className={styles.edited}>
      {t("notes.experimentEdited")}
    </Link>
  );
}
