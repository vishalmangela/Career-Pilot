import type { Metadata } from "next";
import type { ReactNode } from "react";

export const metadata: Metadata = { title: "Presentation view" };

/** Outside the application shell on purpose: no navigation, no notifications, nothing but the presentation view. */
export default function PresentLayout({ children }: { children: ReactNode }) {
  return <main className="mx-auto min-h-dvh max-w-4xl px-5 py-6">{children}</main>;
}
