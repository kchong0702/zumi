import { useQuery } from "@tanstack/react-query";
import { Command } from "cmdk";
import { FileText, House, Table } from "lucide-react";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";
import { notesQueryOptions } from "@/shared/api/notes";
import Dialog from "@/shared/components/Dialog";
import styles from "@/shared/components/palette.module.css";
import { noteLink } from "@/shared/lib/wikiPath";
import { pages } from "../lib/pages";
import { useNavigationStore } from "../state/navigationStore";

function NoteItems({ goTo }: { goTo: (path: string) => void }) {
  const { data: notes } = useQuery(notesQueryOptions);
  return notes?.map(({ path, title, subject }) => (
    <Command.Item
      key={path}
      value={path}
      keywords={[title]}
      className={styles.item}
      onSelect={() => goTo(noteLink(path))}
    >
      <FileText />
      {title}
      <span className={styles.subject}>{subject}</span>
    </Command.Item>
  ));
}

export default function CommandPalette() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { dialog, open, close } = useNavigationStore();

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "k" || !(event.metaKey || event.ctrlKey)) return;
      event.preventDefault();
      open("commands");
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open]);

  function goTo(path: string) {
    close();
    void navigate(path);
  }

  return (
    <Dialog
      label={t("navigation.commands")}
      open={dialog === "commands"}
      onClose={close}
      className={styles.dialog}
    >
      <Command label={t("navigation.commands")}>
        <Command.Input
          className={styles.input}
          placeholder={t("navigation.goTo")}
        />
        <Command.List className={styles.list}>
          <Command.Empty className={styles.empty}>
            {t("navigation.nothing")}
          </Command.Empty>
          <Command.Item className={styles.item} onSelect={() => goTo("/")}>
            <House />
            {t("navigation.home")}
          </Command.Item>
          {pages.map(({ key, path, icon: Icon }) => (
            <Command.Item
              key={key}
              className={styles.item}
              onSelect={() => goTo(path)}
            >
              <Icon />
              {t(`navigation.pages.${key}`)}
            </Command.Item>
          ))}
          <Command.Item
            className={styles.item}
            onSelect={() => open("capabilities")}
          >
            <Table />
            {t("capabilities.title")}
          </Command.Item>
          <NoteItems goTo={goTo} />
        </Command.List>
      </Command>
    </Dialog>
  );
}
