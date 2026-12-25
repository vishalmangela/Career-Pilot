import type { AnchorHTMLAttributes, ReactNode } from "react";

/**
 * Stands in for `next/link` when the shared components are built outside Next.js. The companion has one
 * window and no routes, so a link is a plain anchor; links to the web app open in the system browser.
 */
export default function Link({ href, children, ...rest }: Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href"> & { href: string; children?: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" {...rest}>
      {children}
    </a>
  );
}
