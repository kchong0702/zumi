import { Command } from "cmdk";
import { House, Table } from "lucide-react";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";
import Dialog from "@/shared/components/Dialog";
import { capabilities } from "../lib/capabilities";
import { useNavigationStore } from "../state/navigationStore";
import styles from "./CommandPalette.module.css";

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
          {capabilities.map(({ key, path, icon: Icon }) => (
            <Command.Item
              key={key}
              className={styles.item}
              onSelect={() => goTo(path)}
            >
              <Icon />
              {t(`capabilities.${key}.name`)}
            </Command.Item>
          ))}
          <Command.Item
            className={styles.item}
            onSelect={() => open("capabilities")}
          >
            <Table />
            {t("navigation.capabilities")}
          </Command.Item>
        </Command.List>
      </Command>
    </Dialog>
  );
}
