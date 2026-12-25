import type { CSSProperties, ReactNode } from "react";
import { cn, fmtNumber, TONE_VAR, type Tone } from "@/lib/utils";

export function PageHeader({ title, lead, actions }: { title: string; lead?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3 border-b border-rule pb-4">
      <div className="min-w-0">
        <h1>{title}</h1>
        {lead ? <p className="prose-measure mt-1 text-ink-2">{lead}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function Section({
  title,
  lead,
  actions,
  children,
  className,
  id,
}: {
  title?: ReactNode;
  lead?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  id?: string;
}) {
  return (
    <section className={cn("mb-8", className)} aria-labelledby={id && title ? `${id}-h` : undefined} id={id}>
      {title || actions ? (
        <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
          <div className="min-w-0">
            {title ? <h2 id={id ? `${id}-h` : undefined}>{title}</h2> : null}
            {lead ? <p className="prose-measure mt-0.5 text-sm text-ink-2">{lead}</p> : null}
          </div>
          {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </section>
  );
}

/** Plain bordered surface for forms and detail blocks. */
export function Panel({ children, className, ...rest }: { children: ReactNode; className?: string } & React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={cn("rounded-md border border-rule bg-surface p-4", className)} {...rest}>
      {children}
    </div>
  );
}

/**
 * The strip: one record on one line with its state on the left edge. Used for every list of things
 * that have a status (applications, approvals, facts, runs).
 */
export function Strip({
  tone = "neutral",
  children,
  className,
  as: Tag = "div",
  ...rest
}: { tone?: Tone; children: ReactNode; className?: string; as?: "div" | "li" | "article" } & React.HTMLAttributes<HTMLElement>) {
  const style = { ["--strip" as string]: TONE_VAR[tone] } as CSSProperties;
  return (
    <Tag className={cn("strip", className)} style={style} {...rest}>
      <span className="strip-tab" aria-hidden />
      <div className="min-w-0 px-4 py-3">{children}</div>
    </Tag>
  );
}

export function KeyValue({ items, className, columns = 2 }: { items: Array<[ReactNode, ReactNode]>; className?: string; columns?: 1 | 2 | 3 }) {
  return (
    <dl className={cn("grid gap-x-6 gap-y-2 text-sm", columns === 1 ? "grid-cols-1" : columns === 2 ? "sm:grid-cols-2" : "sm:grid-cols-2 lg:grid-cols-3", className)}>
      {items.map(([k, v], i) => (
        <div key={i} className="min-w-0">
          <dt className="text-xs font-semibold text-ink-2">{k}</dt>
          <dd className="break-words text-ink">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A count with its name. No decoration: the number is the content. */
export function Stat({ label, value, note, tone }: { label: string; value: ReactNode; note?: ReactNode; tone?: Tone }) {
  return (
    <div className="min-w-0 border-l-2 pl-3" style={{ borderColor: tone ? TONE_VAR[tone] : "var(--rule)" }}>
      <p className="text-xs font-semibold text-ink-2">{label}</p>
      <p className="num font-display text-2xl font-semibold text-ink">{value}</p>
      {note ? <p className="text-xs text-ink-2">{note}</p> : null}
    </div>
  );
}

/**
 * Score bar with band ticks. The bands are the product's own (60, 70, 80, 90); the bar shows where a
 * score sits against them instead of a bare number.
 */
export function ScoreBar({ score, label, max = 100, ticks = [60, 70, 80, 90], className }: { score: number | null | undefined; label: string; max?: number; ticks?: number[]; className?: string }) {
  const v = score === null || score === undefined ? null : Math.max(0, Math.min(max, score));
  return (
    <div className={cn("min-w-28", className)}>
      <div
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={v ?? undefined}
        aria-valuetext={v === null ? "not scored" : `${fmtNumber(v, 1)} of ${max}`}
        className="relative h-2.5 rounded-sm bg-sunken"
      >
        {v !== null ? <div className="absolute inset-y-0 left-0 rounded-sm bg-airway" style={{ width: `${(v / max) * 100}%` }} /> : null}
        {ticks.map((t) => (
          <span key={t} aria-hidden className="absolute -top-0.5 h-3.5 w-px bg-ink-2/60" style={{ left: `${(t / max) * 100}%` }} />
        ))}
      </div>
    </div>
  );
}

/** Part of a whole, e.g. earned points of a weight, or used of a daily cap. */
export function Meter({ value, max, label, tone = "airway" }: { value: number; max: number; label: string; tone?: Tone }) {
  const pct = max > 0 ? Math.max(0, Math.min(1, value / max)) : 0;
  return (
    <div role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={value} aria-valuetext={`${fmtNumber(value, 1)} of ${fmtNumber(max, 1)}`} className="h-2 rounded-sm bg-sunken">
      <div className="h-full rounded-sm" style={{ width: `${pct * 100}%`, background: TONE_VAR[tone] }} />
    </div>
  );
}

export function Toolbar({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("mb-4 flex flex-wrap items-end gap-3", className)}>{children}</div>;
}
