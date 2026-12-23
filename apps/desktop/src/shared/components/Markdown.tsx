import { memo, type ReactNode } from "react";
import ReactMarkdown, { type Options } from "react-markdown";
import remarkGfm from "remark-gfm";
import ExternalLink from "./ExternalLink";
import styles from "./Markdown.module.css";

const shared: Options["components"] = {
  a: ({ href, children }) => (
    <ExternalLink href={href}>{children}</ExternalLink>
  ),
  img: ({ src, alt }) =>
    typeof src === "string" ? (
      <ExternalLink href={src}>{alt || src}</ExternalLink>
    ) : null,
  table: ({ children }: { children?: ReactNode }) => (
    <div className={styles.table}>
      <table>{children}</table>
    </div>
  ),
};

function Markdown({
  children,
  remarkPlugins,
  components,
  ...options
}: Options) {
  return (
    <div className={styles.markdown}>
      <ReactMarkdown
        {...options}
        remarkPlugins={[remarkGfm, ...(remarkPlugins ?? [])]}
        components={{ ...shared, ...components }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}

export default memo(Markdown);
