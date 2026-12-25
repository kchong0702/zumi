import { useTranslation } from "react-i18next";
import Markdown from "@/shared/components/Markdown";
import { useSmoothText } from "@/shared/lib/useSmoothText";
import { withFileNames } from "../lib/attachments";

export default function ZumiAnswer({ children }: { children: string }) {
  const { t } = useTranslation();
  const answer = withFileNames(
    children.replace(/(?<=[\d\u2069])\s*\[run_\d+:\w+\]/g, ""),
  ).replace(
    /(?:untitled, )?asset:[0-9a-f]{64}/g,
    t("chat.attachments.yourFile"),
  );
  return <Markdown>{useSmoothText(answer)}</Markdown>;
}
