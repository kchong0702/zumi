import { useTranslation } from "react-i18next";
import { useDiagram } from "../hooks/useNotes";

export default function Diagram({ source }: { source: string }) {
  const { t } = useTranslation();
  const { data: drawn } = useDiagram(source);
  return drawn ? (
    <img
      src={`data:image/svg+xml,${encodeURIComponent(drawn.svg)}`}
      width={drawn.width}
      alt={t("notes.diagram")}
    />
  ) : (
    <code>{source}</code>
  );
}
