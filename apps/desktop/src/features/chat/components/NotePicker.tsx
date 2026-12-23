import { Command } from "cmdk";
import { FileText } from "lucide-react";
import { useTranslation } from "react-i18next";
import button from "@/shared/components/button.module.css";
import Dialog from "@/shared/components/Dialog";
import palette from "@/shared/components/palette.module.css";
import { useNotes } from "../hooks/useExperiments";

export default function NotePicker({
  open,
  onClose,
  onPick,
}: {
  open: boolean;
  onClose: () => void;
  onPick: (path: string) => void;
}) {
  const { t } = useTranslation();
  const { data: notes, isError, refetch } = useNotes();
  return (
    <Dialog
      label={t("chat.experiment.pickNote")}
      open={open}
      onClose={onClose}
      className={palette.dialog}
    >
      <Command label={t("chat.experiment.pickNote")}>
        <Command.Input
          className={palette.input}
          placeholder={t("chat.experiment.pickNote")}
        />
        <Command.List className={palette.list}>
          {notes ? (
            <Command.Empty className={palette.empty}>
              {t(notes.length ? "navigation.nothing" : "notes.empty")}
            </Command.Empty>
          ) : isError ? (
            <p role="alert" className={palette.empty}>
              {t("notes.loadFailed")}{" "}
              <button
                type="button"
                className={button.quiet}
                onClick={() => void refetch()}
              >
                {t("common.retry")}
              </button>
            </p>
          ) : (
            <p role="status" className={palette.empty}>
              {t("common.loading")}
            </p>
          )}
          {notes?.map(({ path, title, subject }) => (
            <Command.Item
              key={path}
              value={path}
              keywords={[title]}
              className={palette.item}
              onSelect={() => onPick(path)}
            >
              <FileText />
              {title}
              <span className={palette.subject}>{subject}</span>
            </Command.Item>
          ))}
        </Command.List>
      </Command>
    </Dialog>
  );
}
