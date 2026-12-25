"use client";

import type { ReactNode } from "react";
import { Dialog as D, Tabs as T } from "radix-ui";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  children,
  wide,
  footer,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: ReactNode;
  children: ReactNode;
  wide?: boolean;
  footer?: ReactNode;
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className="fixed inset-0 z-40 bg-ink/45" />
        <D.Content
          className={cn(
            "fixed top-1/2 left-1/2 z-50 flex max-h-[90dvh] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col rounded-md border border-rule bg-paper",
            wide ? "max-w-4xl" : "max-w-xl",
          )}
          {...(description ? {} : { "aria-describedby": undefined })}
        >
          <div className="flex items-start justify-between gap-4 border-b border-rule px-5 py-4">
            <div className="min-w-0">
              <D.Title className="font-display text-xl font-semibold">{title}</D.Title>
              {description ? <D.Description className="mt-1 text-sm text-ink-2">{description}</D.Description> : null}
            </div>
            <D.Close className="rounded-sm p-1.5 text-ink-2 hover:bg-sunken hover:text-ink" aria-label="Close">
              <X size={18} aria-hidden />
            </D.Close>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
          {footer ? <div className="flex flex-wrap justify-end gap-2 border-t border-rule px-5 py-3">{footer}</div> : null}
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}

export function Tabs({
  tabs,
  value,
  onValueChange,
  label,
  className,
}: {
  tabs: Array<{ value: string; label: ReactNode; content: ReactNode; count?: number | null }>;
  value: string;
  onValueChange: (v: string) => void;
  label: string;
  className?: string;
}) {
  return (
    <T.Root value={value} onValueChange={onValueChange} className={className}>
      <T.List aria-label={label} className="mb-5 flex flex-wrap gap-x-1 border-b border-rule">
        {tabs.map((t) => (
          <T.Trigger
            key={t.value}
            value={t.value}
            data-testid={`tab-${t.value}`}
            className="-mb-px border-b-2 border-transparent px-3 py-2 text-sm font-semibold text-ink-2 hover:text-ink data-[state=active]:border-airway data-[state=active]:text-ink"
          >
            {t.label}
            {t.count !== undefined && t.count !== null ? <span className="num ml-1.5 text-xs font-normal text-ink-2">{t.count}</span> : null}
          </T.Trigger>
        ))}
      </T.List>
      {tabs.map((t) => (
        <T.Content key={t.value} value={t.value} className="outline-none">
          {t.content}
        </T.Content>
      ))}
    </T.Root>
  );
}
