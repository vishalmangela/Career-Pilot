"use client";

import { useId, useMemo, useState, type ReactNode } from "react";
import { ArrowDown, ArrowUp, Search } from "lucide-react";
import { cn } from "@/lib/utils";
import { EmptyState } from "./feedback";
import { Input } from "./form";

export type Column<R> = {
  key: string;
  header: string;
  cell: (row: R) => ReactNode;
  /** value used for sorting and searching; leave out for columns that hold only actions */
  value?: (row: R) => string | number | null | undefined;
  align?: "left" | "right";
  className?: string;
  /** hide on narrow screens; the first column always stays */
  wide?: boolean;
};

/** Case-insensitive match of every word of `query` against the searchable text of a row. */
export function matches(text: string, query: string): boolean {
  const hay = text.toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((w) => hay.includes(w));
}

export function sortRows<R>(rows: R[], value: ((row: R) => string | number | null | undefined) | undefined, dir: "asc" | "desc"): R[] {
  if (!value) return rows;
  const out = [...rows].sort((a, b) => {
    const x = value(a);
    const y = value(b);
    // empty values go last in both directions
    if (x === null || x === undefined || x === "") return y === null || y === undefined || y === "" ? 0 : 1;
    if (y === null || y === undefined || y === "") return -1;
    const cmp = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true, sensitivity: "base" });
    return dir === "asc" ? cmp : -cmp;
  });
  return out;
}

export function DataTable<R>({
  rows,
  columns,
  rowKey,
  caption,
  searchable = true,
  searchLabel = "Search this table",
  filters,
  emptyTitle = "Nothing here yet",
  emptyHint,
  initialSort,
  pageSize = 50,
  testId,
  toolbar,
}: {
  rows: R[];
  columns: Column<R>[];
  rowKey: (row: R) => string;
  caption: string;
  searchable?: boolean;
  searchLabel?: string;
  filters?: ReactNode;
  emptyTitle?: string;
  emptyHint?: ReactNode;
  initialSort?: { key: string; dir: "asc" | "desc" };
  pageSize?: number;
  testId?: string;
  toolbar?: ReactNode;
}) {
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState(initialSort ?? null);
  const [shown, setShown] = useState(pageSize);
  const searchId = useId();

  const visible = useMemo(() => {
    let out = rows;
    if (query.trim()) {
      out = out.filter((r) => matches(columns.map((c) => c.value?.(r) ?? "").join(" "), query));
    }
    if (sort) out = sortRows(out, columns.find((c) => c.key === sort.key)?.value, sort.dir);
    return out;
  }, [rows, query, sort, columns]);

  const page = visible.slice(0, shown);

  return (
    <div data-testid={testId}>
      {searchable || filters || toolbar ? (
        <div className="mb-3 flex flex-wrap items-end gap-3">
          {searchable ? (
            <div className="flex min-w-56 flex-1 flex-col gap-1 sm:max-w-xs">
              <label htmlFor={searchId} className="text-xs font-semibold text-ink-2">
                {searchLabel}
              </label>
              <div className="relative">
                <Search size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-ink-2" />
                <Input id={searchId} type="search" value={query} onChange={(e) => { setQuery(e.target.value); setShown(pageSize); }} className="h-9 pl-8 text-sm" data-testid={testId ? `${testId}-search` : undefined} />
              </div>
            </div>
          ) : null}
          {filters}
          {toolbar ? <div className="ml-auto flex flex-wrap items-end gap-2">{toolbar}</div> : null}
        </div>
      ) : null}
      {rows.length === 0 ? (
        <EmptyState title={emptyTitle}>{emptyHint}</EmptyState>
      ) : visible.length === 0 ? (
        <EmptyState title="No rows match">Change the search or the filters to see more.</EmptyState>
      ) : (
        <div className="overflow-x-auto rounded-md border border-rule bg-surface">
          <table className="w-full border-collapse text-left text-sm">
            <caption className="sr-only">{caption}</caption>
            <thead>
              <tr className="border-b border-rule bg-sunken/60">
                {columns.map((c) => {
                  const active = sort?.key === c.key;
                  return (
                    <th key={c.key} scope="col" aria-sort={active ? (sort!.dir === "asc" ? "ascending" : "descending") : undefined} className={cn("px-3 py-2 text-xs font-semibold text-ink-2", c.align === "right" && "text-right", c.wide && "hidden md:table-cell")}>
                      {c.value ? (
                        <button
                          type="button"
                          className={cn("inline-flex items-center gap-1 rounded-sm hover:text-ink", active && "text-ink")}
                          onClick={() => setSort(active ? { key: c.key, dir: sort!.dir === "asc" ? "desc" : "asc" } : { key: c.key, dir: "asc" })}
                        >
                          {c.header}
                          {active ? sort!.dir === "asc" ? <ArrowUp size={12} aria-hidden /> : <ArrowDown size={12} aria-hidden /> : null}
                        </button>
                      ) : (
                        c.header
                      )}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {page.map((r) => (
                <tr key={rowKey(r)} className="border-b border-rule last:border-b-0 hover:bg-sunken/40">
                  {columns.map((c) => (
                    <td key={c.key} className={cn("px-3 py-2 align-top", c.align === "right" && "text-right", c.wide && "hidden md:table-cell", c.className)}>
                      {c.cell(r)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > 0 ? (
        <p className="mt-2 flex flex-wrap items-center gap-3 text-xs text-ink-2" data-testid={testId ? `${testId}-count` : undefined}>
          <span>
            Showing {page.length} of {visible.length}
            {visible.length !== rows.length ? ` (${rows.length} in total)` : ""}
          </span>
          {visible.length > shown ? (
            <button type="button" className="font-semibold text-airway hover:underline" onClick={() => setShown((n) => n + pageSize)}>
              Show {Math.min(pageSize, visible.length - shown)} more
            </button>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}
