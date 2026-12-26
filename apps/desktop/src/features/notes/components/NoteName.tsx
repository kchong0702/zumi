import { useTranslation } from "react-i18next";
import { useNotes } from "../hooks/useNotes";

export default function NoteName({ path }: { path: string }) {
  const { t } = useTranslation();
  const note = useNotes().data?.find((listed) => listed.path === path);
  return note
    ? [note.subject, note.title].filter(Boolean).join(" / ")
    : t("notes.title");
}
