import {
  HighlightStyle,
  indentUnit,
  syntaxHighlighting,
} from "@codemirror/language";
import { EditorView } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import CodeMirror from "@uiw/react-codemirror";
import { useMemo } from "react";
import { highlighting, languageOf } from "../lib/languages";
import styles from "./CodeEditor.module.css";

const colours = [
  indentUnit.of("    "),
  syntaxHighlighting(
    HighlightStyle.define([
      { tag: [tags.keyword, tags.processingInstruction], color: "var(--kw)" },
      { tag: [tags.heading, tags.self], color: "var(--kw)" },
      { tag: [tags.typeName, tags.className], color: "var(--ty)" },
      {
        tag: [
          tags.function(tags.variableName),
          tags.function(tags.definition(tags.variableName)),
          tags.function(tags.propertyName),
          tags.macroName,
        ],
        color: "var(--fn)",
      },
      { tag: [tags.string, tags.character], color: "var(--grn)" },
      { tag: [tags.number, tags.bool, tags.null], color: "var(--amb)" },
      { tag: [tags.comment, tags.meta], color: "var(--t3)" },
      { tag: [tags.link, tags.url], color: "var(--acc)" },
      { tag: tags.strong, fontWeight: "600" },
      { tag: tags.emphasis, fontStyle: "italic" },
    ]),
  ),
];

export default function CodeEditor({
  path,
  text,
  onChange,
}: {
  path: string;
  text: string;
  onChange: (text: string) => void;
}) {
  const extensions = useMemo(
    () => [
      colours,
      highlighting[languageOf(path)],
      EditorView.contentAttributes.of({ "aria-label": path }),
    ],
    [path],
  );
  return (
    <CodeMirror
      className={styles.editor}
      height="100%"
      theme="none"
      value={text}
      onChange={onChange}
      extensions={extensions}
      basicSetup={{
        autocompletion: false,
        foldGutter: false,
        searchKeymap: false,
      }}
    />
  );
}
