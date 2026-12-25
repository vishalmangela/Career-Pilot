"use client";

import type { ReactNode } from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import { describeError } from "@/lib/api/hooks";
import { cn, humanize, toneFor, type Tone } from "@/lib/utils";
import { Button } from "./button";

const TONE_TEXT: Record<Tone, string> = {
  neutral: "text-ink-2 border-rule",
  airway: "text-airway border-airway",
  clearance: "text-clearance border-clearance",
  terrain: "text-terrain border-terrain",
  caution: "text-caution border-caution",
  alert: "text-alert border-alert",
};

/** A status word. The colour repeats what the word says; it never carries meaning alone. */
export function Badge({ tone = "neutral", children, className, title }: { tone?: Tone; children: ReactNode; className?: string; title?: string }) {
  return (
    <span title={title} className={cn("inline-flex items-center rounded-sm border bg-surface px-1.5 py-px text-xs font-semibold whitespace-nowrap", TONE_TEXT[tone], className)}>
      {children}
    </span>
  );
}

export function Status({ value, label, className }: { value: string | null | undefined; label?: string; className?: string }) {
  if (!value) return <Badge className={className}>Not set</Badge>;
  return (
    <Badge tone={toneFor(value)} className={className}>
      {label ?? humanize(value)}
    </Badge>
  );
}

/** How a result was obtained: mock, sandbox, local or live. Never shown as "verified" unless it is live. */
export function Evidence({ label, live }: { label: string | null | undefined; live?: boolean }) {
  const v = label ?? "untested";
  const text = v === "live" && live !== false ? "Live verified" : v === "untested" ? "Not tested" : `${humanize(v)} evidence only`;
  return (
    <Badge tone={v === "live" && live !== false ? "terrain" : v === "untested" ? "neutral" : "caution"} title="How this integration has been exercised so far">
      {text}
    </Badge>
  );
}

export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <span role="status" className="inline-flex items-center gap-2 text-sm text-ink-2">
      <span aria-hidden className="h-4 w-4 animate-spin rounded-full border-2 border-airway border-r-transparent" />
      {label}
    </span>
  );
}

export function Notice({ tone = "airway", title, children, className, action }: { tone?: Tone; title?: ReactNode; children?: ReactNode; className?: string; action?: ReactNode }) {
  return (
    <div className={cn("strip", className)} style={{ ["--strip" as string]: `var(--${tone === "neutral" ? "rule" : tone})` }} role={tone === "alert" ? "alert" : "note"}>
      <span className="strip-tab" aria-hidden />
      <div className="flex flex-wrap items-start justify-between gap-3 px-4 py-3">
        <div className="min-w-0 text-sm">
          {title ? <p className="font-semibold text-ink">{title}</p> : null}
          {children ? <div className={cn("text-ink-2", title ? "mt-0.5" : "")}>{children}</div> : null}
        </div>
        {action}
      </div>
    </div>
  );
}

export function EmptyState({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="rounded-md border border-dashed border-rule bg-surface px-5 py-8 text-center" data-testid="empty-state">
      <p className="font-display text-lg font-semibold text-ink">{title}</p>
      {children ? <p className="mx-auto mt-1 max-w-prose text-sm text-ink-2">{children}</p> : null}
      {action ? <div className="mt-4 flex justify-center gap-2">{action}</div> : null}
    </div>
  );
}

export function ErrorState({ error, onRetry, what = "This information" }: { error: unknown; onRetry?: () => void; what?: string }) {
  const d = describeError(error);
  return (
    <div className="strip" style={{ ["--strip" as string]: "var(--alert)" }} role="alert" data-testid="error-state">
      <span className="strip-tab" aria-hidden />
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="min-w-0 text-sm">
          <p className="font-semibold text-ink">{what} could not be loaded.</p>
          <p className="text-ink-2">
            {d.title}
            {d.detail ? ` ${d.detail}` : ""}
          </p>
          {d.reference ? <p className="mt-1 text-xs text-ink-2">Reference {d.reference}</p> : null}
        </div>
        {onRetry ? (
          <Button size="sm" onClick={onRetry}>
            Try again
          </Button>
        ) : null}
      </div>
    </div>
  );
}

export function Skeleton({ lines = 3, className }: { lines?: number; className?: string }) {
  return (
    <div className={cn("flex flex-col gap-2", className)} role="status" aria-label="Loading" data-testid="loading-state">
      {Array.from({ length: lines }).map((_, i) => (
        <div key={i} className="h-9 animate-pulse rounded-sm bg-sunken" style={{ width: `${100 - ((i * 13) % 35)}%` }} />
      ))}
    </div>
  );
}

/**
 * Renders the four states of a query in one place: loading, failure with retry, empty, and the data.
 */
export function QueryState<T>({
  query,
  children,
  empty,
  isEmpty,
  what,
  lines,
}: {
  query: UseQueryResult<T, unknown>;
  children: (data: T) => ReactNode;
  empty?: ReactNode;
  isEmpty?: (data: T) => boolean;
  what?: string;
  lines?: number;
}) {
  if (query.isPending) return <Skeleton lines={lines} />;
  if (query.isError) return <ErrorState error={query.error} onRetry={() => void query.refetch()} what={what} />;
  const data = query.data as T;
  const none = isEmpty ? isEmpty(data) : Array.isArray(data) && data.length === 0;
  if (none && empty) return <>{empty}</>;
  return <>{children(data)}</>;
}
