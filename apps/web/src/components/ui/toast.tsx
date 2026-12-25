"use client";

import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export type Toast = { id: number; tone: "ok" | "error" | "info"; title: string; detail?: string; reference?: string };
type ToastApi = { show: (t: Omit<Toast, "id">) => void };

const Ctx = createContext<ToastApi>({ show: () => undefined });

export function useToast(): ToastApi {
  return useContext(Ctx);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const seq = useRef(0);
  const dismiss = useCallback((id: number) => setItems((xs) => xs.filter((x) => x.id !== id)), []);
  const show = useCallback(
    (t: Omit<Toast, "id">) => {
      const id = ++seq.current;
      setItems((xs) => [...xs.slice(-3), { ...t, id }]);
      // errors stay until dismissed: they carry a reference the person may need to copy
      if (t.tone !== "error") window.setTimeout(() => dismiss(id), 6000);
    },
    [dismiss],
  );
  const value = useMemo(() => ({ show }), [show]);
  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="pointer-events-none fixed inset-x-0 bottom-0 z-[60] flex flex-col items-end gap-2 p-4" aria-live="polite" aria-relevant="additions">
        {items.map((t) => (
          <div
            key={t.id}
            role={t.tone === "error" ? "alert" : "status"}
            data-testid={`toast-${t.tone}`}
            className={cn(
              "pointer-events-auto flex w-full max-w-md items-start gap-3 rounded-md border bg-surface px-4 py-3 text-sm shadow-[0_2px_0_0_var(--rule)]",
              t.tone === "error" ? "border-alert" : t.tone === "ok" ? "border-terrain" : "border-rule",
            )}
          >
            <span aria-hidden className={cn("mt-1 h-2.5 w-2.5 shrink-0 rounded-full", t.tone === "error" ? "bg-alert" : t.tone === "ok" ? "bg-terrain" : "bg-airway")} />
            <div className="min-w-0 flex-1">
              <p className="font-semibold text-ink">{t.title}</p>
              {t.detail ? <p className="mt-0.5 break-words text-ink-2">{t.detail}</p> : null}
              {t.reference ? <p className="mt-1 text-xs text-ink-2">Reference {t.reference}</p> : null}
            </div>
            <button type="button" onClick={() => dismiss(t.id)} className="rounded-sm p-1 text-ink-2 hover:bg-sunken hover:text-ink" aria-label="Dismiss message">
              <X size={16} aria-hidden />
            </button>
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}
