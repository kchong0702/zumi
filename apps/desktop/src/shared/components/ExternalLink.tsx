import type { ReactNode } from "react";
import { isWebAddress } from "@/shared/lib/isWebAddress";

export default function ExternalLink({
  href,
  className,
  children,
}: {
  href?: string;
  className?: string;
  children: ReactNode;
}) {
  if (!href || !isWebAddress(href)) return children;
  return (
    <a href={href} target="_blank" rel="noreferrer" className={className}>
      {children}
    </a>
  );
}
