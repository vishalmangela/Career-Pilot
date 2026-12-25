"use client";

import Link from "next/link";
import { useState } from "react";
import { useDownload, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { VBars } from "@/components/ui/chart";
import { EmptyState, Notice, QueryState } from "@/components/ui/feedback";
import { Checkbox, FilterSelect } from "@/components/ui/form";
import { Meter, PageHeader, Section, Stat, Strip } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDate, fmtMs, fmtNumber, humanize, type Rec } from "@/lib/utils";

const PERIODS = [
  { value: "1", label: "Last 24 hours" },
  { value: "7", label: "Last 7 days" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
];

/** Model calls cost fractions of a unit: keep four decimals below one, never round a real cost to zero. */
function fmtCost(value: number | null | undefined, currency?: string | null): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "not stated";
  const n = new Intl.NumberFormat(undefined, { maximumFractionDigits: Math.abs(value) < 1 ? 4 : 2 }).format(value);
  return currency ? `${currency} ${n}` : n;
}

function costText(byCurrency: Rec | undefined): string {
  const entries = Object.entries(byCurrency ?? {});
  if (!entries.length) return "0";
  return entries.map(([cur, v]) => fmtCost(Number(v), cur)).join(" + ");
}

function Breakdown({ rows, label, name, testId }: { rows: Rec[]; label: string; name: (r: Rec) => string; testId: string }) {
  return (
    <DataTable
      testId={testId}
      rows={rows}
      rowKey={(r) => `${name(r)}|${r.currency ?? ""}|${r.status ?? ""}`}
      caption={`Model calls by ${label.toLowerCase()}`}
      searchLabel={`Search by ${label.toLowerCase()}`}
      emptyTitle="No model call in this period"
      emptyHint="Work done by the built-in rules makes no model call and costs nothing."
      initialSort={{ key: "cost", dir: "desc" }}
      columns={[
        { key: "name", header: label, value: name, cell: (r) => <span className="font-semibold break-all">{name(r)}</span> },
        { key: "calls", header: "Calls", value: (r) => r.calls, align: "right", cell: (r) => <span className="num">{fmtNumber(r.calls)}</span> },
        { key: "failed", header: "Failed", value: (r) => r.failed, align: "right", cell: (r) => <span className={r.failed ? "num text-alert" : "num"}>{fmtNumber(r.failed)}</span> },
        { key: "in", header: "Tokens in", value: (r) => r.tokens_in, align: "right", cell: (r) => <span className="num">{fmtNumber(r.tokens_in)}</span>, wide: true },
        { key: "out", header: "Tokens out", value: (r) => r.tokens_out, align: "right", cell: (r) => <span className="num">{fmtNumber(r.tokens_out)}</span>, wide: true },
        { key: "ms", header: "Average time", value: (r) => r.avg_latency_ms, align: "right", cell: (r) => <span className="num">{fmtMs(r.avg_latency_ms)}</span>, wide: true },
        { key: "cost", header: "Estimated cost", value: (r) => r.cost, align: "right", cell: (r) => <span className="num">{fmtCost(r.cost, r.currency)}</span> },
      ]}
    />
  );
}

export default function CostsPage() {
  const [days, setDays] = useState("30");
  const [mine, setMine] = useState(false);
  const usage = useGet<Rec>("/costs/usage", { query: { days: Number(days), mine } });
  const budgets = useGet<Rec[]>("/costs/budgets");
  const download = useDownload();
  return (
    <>
      <PageHeader
        title="Costs"
        lead="What model calls have cost, by provider, model, capability and day. Figures are estimates from the prices you configured and the token counts reported; they are not an invoice."
        actions={
          <Button onClick={() => download.mutate({ path: "/reports/{report}/export", opts: { path: { report: "costs" }, query: { format: "csv" } }, name: "costs.csv" })} busy={download.isPending} data-testid="costs-export">
            Download as CSV
          </Button>
        }
      />
      <div className="mb-5 flex flex-wrap items-end gap-4">
        <FilterSelect label="Period" value={days} onChange={setDays} options={PERIODS} all={null} testId="costs-period" />
        <Checkbox label="Only my own usage" checked={mine} onChange={(e) => setMine(e.target.checked)} data-testid="costs-mine" />
      </div>

      <QueryState query={usage} what="Usage">
        {(d) => {
          const t = (d.totals ?? {}) as Rec;
          const byDay = ((d.by_day ?? []) as Rec[]).map((r) => ({ ...r, label: fmtDate(r.day) }));
          return (
            <>
              <div className="mb-6 grid grid-cols-2 gap-x-6 gap-y-5 lg:grid-cols-5" data-testid="costs-totals">
                <Stat label="Model calls" value={fmtNumber(t.calls)} note={d.scope === "user" ? "Your own usage" : "Whole account"} />
                <Stat label="Failed calls" value={fmtNumber(t.failed)} tone={t.failed ? "alert" : undefined} />
                <Stat label="Tokens sent" value={fmtNumber(t.tokens_in)} />
                <Stat label="Tokens received" value={fmtNumber(t.tokens_out)} />
                <Stat label="Estimated cost" value={costText(t.cost_by_currency as Rec)} note="Currencies are never added together" />
              </div>
              <p className="mb-6 text-sm text-ink-2" data-testid="costs-basis">
                Basis: {d.cost_basis}. Sample: {fmtNumber(d.sample_size)} call{d.sample_size === 1 ? "" : "s"} in the last {d.days} day{d.days === 1 ? "" : "s"}.
              </p>
              {d.sample_size === 0 ? (
                <EmptyState title="No model call in this period">
                  Everything so far was composed by the built-in rules, which make no model call. Configure a provider under <Link href="/providers">Providers</Link> to let a model re-word results.
                </EmptyState>
              ) : (
                <>
                  <Section title="By day">
                    <VBars testId="costs-by-day" data={byDay} xKey="label" series={[{ key: "calls", label: "Calls", color: "var(--airway)" }]} caption={`Model calls per day over the last ${d.days} days`} />
                  </Section>
                  <Section title="By provider">
                    <Breakdown testId="costs-by-provider" rows={(d.by_provider ?? []) as Rec[]} label="Provider" name={(r) => String(r.provider_name ?? "Unknown")} />
                  </Section>
                  <Section title="By model">
                    <Breakdown testId="costs-by-model" rows={(d.by_model ?? []) as Rec[]} label="Model" name={(r) => `${r.provider_name ?? "Unknown"} / ${r.model ?? "default"}`} />
                  </Section>
                  <Section title="By capability">
                    <Breakdown testId="costs-by-agent" rows={(d.by_agent ?? []) as Rec[]} label="Capability" name={(r) => humanize(r.agent_key ?? "not attributed")} />
                  </Section>
                  <Section title="By operation">
                    <Breakdown testId="costs-by-operation" rows={(d.by_operation ?? []) as Rec[]} label="Operation" name={(r) => `${humanize(r.operation ?? "unknown")} (${humanize(r.status ?? "unknown").toLowerCase()})`} />
                  </Section>
                </>
              )}
            </>
          );
        }}
      </QueryState>

      <Section title="Budgets" lead="A provider with a budget stops being used when the budget is reached. Amounts already reserved for calls in flight count against it." className="mt-8">
        <QueryState query={budgets} what="Budgets" empty={<EmptyState title="No provider configured">Budgets are set per provider under <Link href="/providers">Providers</Link>.</EmptyState>}>
          {(rows) => (
            <ul className="flex flex-col gap-2" data-testid="budgets">
              {rows.map((b) => {
                const over = (b.daily_remaining !== null && b.daily_remaining <= 0) || (b.monthly_remaining !== null && b.monthly_remaining <= 0);
                return (
                  <Strip as="li" key={b.provider_id} tone={over ? "alert" : b.budget_daily || b.budget_monthly ? "terrain" : "neutral"} data-testid="budget-row">
                    <p className="font-semibold">{b.provider}</p>
                    <div className="mt-1 grid gap-4 sm:grid-cols-2">
                      <div>
                        <p className="text-sm">
                          Today: <span className="num">{fmtCost(b.spent_today, b.currency)}</span> {b.budget_daily !== null ? <>of <span className="num">{fmtCost(b.budget_daily, b.currency)}</span></> : "(no daily budget)"}
                        </p>
                        {b.budget_daily ? <Meter value={b.spent_today} max={b.budget_daily} label={`${b.provider} daily budget used`} tone={over ? "alert" : "airway"} /> : null}
                      </div>
                      <div>
                        <p className="text-sm">
                          This month: <span className="num">{fmtCost(b.spent_month, b.currency)}</span> {b.budget_monthly !== null ? <>of <span className="num">{fmtCost(b.budget_monthly, b.currency)}</span></> : "(no monthly budget)"}
                        </p>
                        {b.budget_monthly ? <Meter value={b.spent_month} max={b.budget_monthly} label={`${b.provider} monthly budget used`} tone={over ? "alert" : "airway"} /> : null}
                      </div>
                    </div>
                    <p className="mt-1 text-xs text-ink-2">
                      Reserved for calls in flight: {fmtCost(b.reserved, b.currency)}. Period: {b.period}. Cost basis: {b.cost_basis}.
                    </p>
                  </Strip>
                );
              })}
            </ul>
          )}
        </QueryState>
        {budgets.data?.length ? (
          <Notice tone="neutral" className="mt-3">
            Change a budget in the provider&apos;s settings under <Link href="/providers">Providers</Link>.
          </Notice>
        ) : null}
      </Section>
    </>
  );
}
