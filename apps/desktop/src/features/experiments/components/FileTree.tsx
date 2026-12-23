import { ChevronRight, FileText, Folder } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "@/shared/lib/cn";
import styles from "./FileTree.module.css";

export default function FileTree({
  paths,
  folder = "",
  open,
  edited,
  onOpen,
}: {
  paths: string[];
  folder?: string;
  open: string;
  edited: string[];
  onOpen: (path: string) => void;
}) {
  const { t } = useTranslation();
  const inside = paths.filter((path) => path.startsWith(folder));
  const names = inside.map((path) => path.slice(folder.length).split("/"));
  const folders = names
    .filter(({ length }) => length > 1)
    .map(([name]) => name);
  return (
    <ul className={styles.files}>
      {[...new Set(folders)].map((name) => (
        <li key={name}>
          <details open>
            <summary className={styles.row}>
              <ChevronRight size={12} className={styles.chevron} />
              <Folder size={14} />
              <span className={styles.name}>{name}</span>
            </summary>
            <FileTree
              paths={inside}
              folder={`${folder}${name}/`}
              open={open}
              edited={edited}
              onOpen={onOpen}
            />
          </details>
        </li>
      ))}
      {names
        .filter(({ length }) => length === 1)
        .map(([name]) => {
          const path = `${folder}${name}`;
          return (
            <li key={path}>
              <button
                type="button"
                className={cn(styles.row, path === open && styles.open)}
                aria-current={path === open || undefined}
                onClick={() => onOpen(path)}
              >
                <FileText size={14} />
                <span className={styles.name}>{name}</span>
                {edited.includes(path) && (
                  <span
                    role="img"
                    className={styles.dot}
                    title={t("experiments.edited")}
                    aria-label={t("experiments.edited")}
                  />
                )}
              </button>
            </li>
          );
        })}
    </ul>
  );
}
