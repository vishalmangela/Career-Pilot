"use client";

import type { ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Rec } from "@/lib/utils";

const TICK = { fill: "var(--ink-2)", fontSize: 12 };
const TOOLTIP = {
  contentStyle: { background: "var(--surface)", border: "1px solid var(--rule)", borderRadius: 6, color: "var(--ink)", fontSize: 13 },
  labelStyle: { color: "var(--ink)", fontWeight: 600 },
  itemStyle: { color: "var(--ink)" },
  cursor: { fill: "var(--sunken)", opacity: 0.6 },
};

/** Every chart carries a caption and the same numbers as a table, so the data never depends on the picture. */
function Figure({ caption, table, children, testId }: { caption: string; table: ReactNode; children: ReactNode; testId?: string }) {
  return (
    <figure data-testid={testId}>
      <div role="img" aria-label={caption}>
        {children}
      </div>
      <figcaption className="mt-1 text-xs text-ink-2">{caption}</figcaption>
      <details className="mt-1 text-sm">
        <summary className="cursor-pointer text-ink-2">Show these numbers as a table</summary>
        <div className="mt-2 overflow-x-auto">{table}</div>
      </details>
    </figure>
  );
}

function Table({ head, rows }: { head: string[]; rows: Array<Array<ReactNode>> }) {
  return (
    <table className="w-full text-left text-sm">
      <thead>
        <tr className="border-b border-rule text-xs text-ink-2">
          {head.map((h, i) => (
            <th key={h} className={i ? "px-2 py-1 text-right font-semibold" : "px-2 py-1 font-semibold"}>
              {h}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} className="border-b border-rule last:border-0">
            {r.map((c, j) => (
              <td key={j} className={j ? "num px-2 py-1 text-right" : "px-2 py-1"}>
                {c}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function HBars({
  data, labelKey, valueKey, caption, valueLabel, format = (v) => String(v), color = "var(--airway)", colorFor, testId, max,
}: {
  data: Rec[]; labelKey: string; valueKey: string; caption: string; valueLabel: string; format?: (v: number) => string; color?: string;
  colorFor?: (row: Rec) => string; testId?: string; max?: number;
}) {
  const height = Math.max(120, data.length * 30 + 40);
  return (
    <Figure caption={caption} testId={testId} table={<Table head={["", valueLabel]} rows={data.map((d) => [String(d[labelKey]), format(Number(d[valueKey]))])} />}>
      <ResponsiveContainer width="100%" height={height}>
        <BarChart data={data} layout="vertical" margin={{ top: 4, right: 24, bottom: 4, left: 8 }} barCategoryGap={6}>
          <CartesianGrid horizontal={false} stroke="var(--rule)" />
          <XAxis type="number" tick={TICK} tickFormatter={(v) => format(Number(v))} stroke="var(--rule)" domain={[0, max ?? "auto"]} />
          <YAxis type="category" dataKey={labelKey} tick={TICK} width={150} stroke="var(--rule)" interval={0} />
          <Tooltip {...TOOLTIP} formatter={(v) => [format(Number(v)), valueLabel]} />
          <Bar dataKey={valueKey} name={valueLabel} fill={color} radius={[0, 3, 3, 0]} isAnimationActive={false}>
            {colorFor ? data.map((d, i) => <Cell key={i} fill={colorFor(d)} />) : null}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </Figure>
  );
}

export type Series = { key: string; label: string; color: string; dash?: string };

export function Lines({ data, xKey, series, caption, format = (v) => String(v), testId }: { data: Rec[]; xKey: string; series: Series[]; caption: string; format?: (v: number) => string; testId?: string }) {
  return (
    <Figure caption={caption} testId={testId} table={<Table head={["", ...series.map((s) => s.label)]} rows={data.map((d) => [String(d[xKey]), ...series.map((s) => format(Number(d[s.key] ?? 0)))])} />}>
      <ResponsiveContainer width="100%" height={260}>
        <LineChart data={data} margin={{ top: 8, right: 24, bottom: 4, left: 0 }}>
          <CartesianGrid stroke="var(--rule)" vertical={false} />
          <XAxis dataKey={xKey} tick={TICK} stroke="var(--rule)" />
          <YAxis tick={TICK} stroke="var(--rule)" allowDecimals={false} tickFormatter={(v) => format(Number(v))} width={44} />
          <Tooltip {...TOOLTIP} formatter={(v, name) => [format(Number(v)), name]} />
          <Legend wrapperStyle={{ fontSize: 12, color: "var(--ink-2)" }} />
          {series.map((s) => (
            <Line key={s.key} type="monotone" dataKey={s.key} name={s.label} stroke={s.color} strokeWidth={2} strokeDasharray={s.dash} dot={{ r: 3 }} isAnimationActive={false} />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </Figure>
  );
}

export function VBars({ data, xKey, series, caption, format = (v) => String(v), testId, stacked = false }: { data: Rec[]; xKey: string; series: Series[]; caption: string; format?: (v: number) => string; testId?: string; stacked?: boolean }) {
  return (
    <Figure caption={caption} testId={testId} table={<Table head={["", ...series.map((s) => s.label)]} rows={data.map((d) => [String(d[xKey]), ...series.map((s) => format(Number(d[s.key] ?? 0)))])} />}>
      <ResponsiveContainer width="100%" height={260}>
        <BarChart data={data} margin={{ top: 8, right: 24, bottom: 4, left: 0 }}>
          <CartesianGrid stroke="var(--rule)" vertical={false} />
          <XAxis dataKey={xKey} tick={TICK} stroke="var(--rule)" interval={0} />
          <YAxis tick={TICK} stroke="var(--rule)" allowDecimals={false} tickFormatter={(v) => format(Number(v))} width={44} />
          <Tooltip {...TOOLTIP} formatter={(v, name) => [format(Number(v)), name]} />
          {series.length > 1 ? <Legend wrapperStyle={{ fontSize: 12, color: "var(--ink-2)" }} /> : null}
          {series.map((s) => (
            <Bar key={s.key} dataKey={s.key} name={s.label} fill={s.color} stackId={stacked ? "a" : undefined} radius={[3, 3, 0, 0]} isAnimationActive={false} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </Figure>
  );
}
