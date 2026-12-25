"use client";

import { useCallback, useEffect, useState } from "react";

/**
 * A tab that follows `?tab=` in the address, so a link can open a page on a given tab and the
 * browser's back button returns to the previous one.
 */
export function useTabParam(initial: string, allowed: readonly string[]): [string, (v: string) => void] {
  const [tab, setTab] = useState(initial);
  useEffect(() => {
    const read = () => {
      const t = new URLSearchParams(window.location.search).get("tab");
      setTab(t && allowed.includes(t) ? t : initial);
    };
    read();
    window.addEventListener("popstate", read);
    return () => window.removeEventListener("popstate", read);
    // `allowed` is a constant list at every call site
  }, [initial]);
  const change = useCallback(
    (v: string) => {
      setTab(v);
      const url = new URL(window.location.href);
      if (v === initial) url.searchParams.delete("tab");
      else url.searchParams.set("tab", v);
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    },
    [initial],
  );
  return [tab, change];
}
