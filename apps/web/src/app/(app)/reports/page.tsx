"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";
import { api } from "@/lib/api/client";
import { useAct, useDownload, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { HBars, Lines } from "@/components/ui/chart";
import { Tabs } from "@/components/ui/dialog";
import { Badge, EmptyState, Notice, QueryState } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { PageHeader, Section, Stat } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { useTabParam } from "@/lib/use-tab";
import { fmtDate, fmtNumber, fmtPct, humanize, type Rec } from "@/lib/utils";

const TABS = ["funnel", "trends", "resumes", "time", "exports"] as const;

const RATE_LABEL: Record<string, string> = {
  application_rate: "Application rate", response_rate: "Response rate", interview_rate: "Interview rate", offer_rate: "Offer rate",
  offer_per_interview: "Offers per interview", rejection_rate: "Rejection rate",
};

const REPORT_TEXT: Record<string, string> = {
  applications: "Every application with its status, employer, role, pinned document revisions and dates.",
  jobs: "Every posting with its source, score, band and eligibility.",
  funnel: "Stage counts and rates with their denominators.",
  sources: "Applications and responses by job source.",
  skills: "Skill demand across your postings and your evidence gaps.",
  salary: "Salary observations with source, currency and date.",
  costs: "Model calls and estimated cost by provider, model and day.",
  time_saved: "The time-saved estimate and the assumptions behind it.",
};

/** A rate always shown with what was counted: "33% (1 of 3)". An empty denominator is "no data", never 0%. */
function Rate({ rate }: { rate: Rec | null | undefined }) {
  if (!rate) return <span className="text-ink-2">no data</span>;
  return (
    <span className="num whitespace-nowrap">
      {fmtPct(rate.value, 0)} <span className="text-ink-2">({fmtNumber(rate.numerator)} of {fmtNumber(rate.denominator)})</span>
      {rate.small_sample && rate.denominator > 0 ? <Badge tone="caution" className="ml-1.5">Small sample</Badge> : null}
    </span>
  );
}

function Funnel({ d }: { d: Rec }) {
  const stages = (d.stages ?? []) as Rec[];
  const rates = Object.entries((d.rates ?? {}) as Record<string, Rec>);
  const outcomes = (d.outcomes ?? {}) as Rec;
  const method = (d.method ?? {}) as Rec;
  const total = stages.reduce((a, s) => a + Number(s.count ?? 0), 0);
  if (!total) return <EmptyState title="Nothing to count yet">Import postings and start an application to see the funnel. <Link href="/jobs">Go to discovery</Link>.</EmptyState>;
  return (
    <>
      <Section title="Stages" lead={method.stage}>
        <HBars testId="funnel-chart" data={stages} labelKey="label" valueKey="count" valueLabel="Count" caption="Jobs and applications that reached each stage in the period" format={(v) => fmtNumber(v)} />
        <div className="mt-4 grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-3" data-testid="funnel-outcomes">
          <Stat label="Rejected" value={fmtNumber(outcomes.rejected)} />
          <Stat label="Rejected after submission" value={fmtNumber(outcomes.rejected_after_submission)} />
          <Stat label="Withdrawn" value={fmtNumber(outcomes.withdrawn)} />
        </div>
      </Section>
      <Section title="Rates" lead={method.cohort}>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm" data-testid="funnel-rates">
            <thead>
              <tr className="border-b border-rule text-xs text-ink-2">
                <th className="px-2 py-1 font-semibold">Rate</th>
                <th className="px-2 py-1 font-semibold">Value (what was counted)</th>
                <th className="px-2 py-1 font-semibold">How it is counted</th>
              </tr>
            </thead>
            <tbody>
              {rates.map(([key, r]) => (
                <tr key={key} className="border-b border-rule align-top last:border-0">
                  <td className="px-2 py-1.5 font-semibold">{RATE_LABEL[key] ?? humanize(key)}</td>
                  <td className="px-2 py-1.5">
                    <Rate rate={r} />
                  </td>
                  <td className="px-2 py-1.5 text-ink-2">{r.method}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-sm text-ink-2">
          {method.small_sample} {method.empty}
        </p>
      </Section>
    </>
  );
}

function Breakdown({ rows, label, testId, withJobs }: { rows: Rec[]; label: string; testId: string; withJobs?: boolean }) {
  return (
    <DataTable
      testId={testId}
      rows={rows}
      rowKey={(r) => String(r.name)}
      caption={`Applications by ${label.toLowerCase()}`}
      searchLabel={`Search by ${label.toLowerCase()}`}
      emptyTitle="No application in this period"
      initialSort={{ key: "applications", dir: "desc" }}
      pageSize={15}
      columns={[
        { key: "name", header: label, value: (r) => r.name, cell: (r) => <span className="font-semibold">{label === "Source" ? humanize(r.name) : r.name}</span> },
        ...(withJobs ? [{ key: "jobs", header: "Postings found", value: (r: Rec) => r.jobs_discovered, align: "right" as const, cell: (r: Rec) => <span className="num">{fmtNumber(r.jobs_discovered)}</span>, wide: true }] : []),
        { key: "applications", header: "Applications", value: (r) => r.applications, align: "right", cell: (r) => <span className="num">{fmtNumber(r.applications)}</span> },
        { key: "submitted", header: "Submitted", value: (r) => r.submitted, align: "right", cell: (r) => <span className="num">{fmtNumber(r.submitted)}</span> },
        { key: "interviews", header: "Interviews", value: (r) => r.interviews, align: "right", cell: (r) => <span className="num">{fmtNumber(r.interviews)}</span>, wide: true },
        { key: "offers", header: "Offers", value: (r) => r.offers, align: "right", cell: (r) => <span className="num">{fmtNumber(r.offers)}</span>, wide: true },
        { key: "rejections", header: "Rejections", value: (r) => r.rejections, align: "right", cell: (r) => <span className="num">{fmtNumber(r.rejections)}</span>, wide: true },
        { key: "response", header: "Response rate", value: (r) => (r.response_rate as Rec | undefined)?.value, cell: (r) => <Rate rate={r.response_rate as Rec} /> },
        { key: "score", header: "Average relevance", value: (r) => r.average_match_score, align: "right", cell: (r) => <span className="num">{fmtNumber(r.average_match_score, 1, "not scored")}</span>, wide: true },
      ]}
    />
  );
}

function Trends({ d }: { d: Rec }) {
  const weekly = ((d.weekly ?? []) as Rec[]).map((w) => ({ ...w, label: fmtDate(w.week_starting) }));
  const method = (d.method ?? {}) as Rec;
  const sample = (d.sample ?? {}) as Rec;
  return (
    <>
      <p className="mb-5 text-sm text-ink-2" data-testid="trends-sample">
        Sample: {fmtNumber(sample.applications)} application{sample.applications === 1 ? "" : "s"} and {fmtNumber(sample.jobs)} posting{sample.jobs === 1 ? "" : "s"} in the period. {method.rates}
      </p>
      <Section title="Week by week" lead={method.weekly}>
        {weekly.length ? (
          <Lines
            testId="trends-weekly"
            data={weekly}
            xKey="label"
            caption="Postings found, applications submitted, responses, interviews, offers and rejections by week"
            series={[
              { key: "jobs_discovered", label: "Postings found", color: "var(--ink-2)", dash: "4 3" },
              { key: "submitted", label: "Submitted", color: "var(--airway)" },
              { key: "responded", label: "Responses", color: "var(--clearance)" },
              { key: "interviews", label: "Interviews", color: "var(--terrain)" },
              { key: "offers", label: "Offers", color: "var(--caution)" },
              { key: "rejections", label: "Rejections", color: "var(--alert)", dash: "2 3" },
            ]}
          />
        ) : (
          <EmptyState title="No activity in this period" />
        )}
      </Section>
      <Section title="By source">
        <Breakdown testId="trends-source" rows={(d.by_source ?? []) as Rec[]} label="Source" withJobs />
      </Section>
      <Section title="By role" lead={method.role}>
        <Breakdown testId="trends-role" rows={(d.by_role ?? []) as Rec[]} label="Role" />
      </Section>
      <Section title="By location" lead={method.location}>
        <Breakdown testId="trends-location" rows={(d.by_location ?? []) as Rec[]} label="Location" />
      </Section>
    </>
  );
}

function Resumes({ d }: { d: Rec }) {
  return (
    <Section title="Resume performance" lead={d.method}>
      <DataTable
        testId="resume-performance"
        rows={(d.variants ?? []) as Rec[]}
        rowKey={(r) => `${r.variant}|${r.length}`}
        caption="Responses and interviews by resume variant"
        searchLabel="Search variants"
        emptyTitle="No resume has been attached to an application yet"
        emptyHint={<Link href="/studio">Open the resume studio</Link>}
        columns={[
          { key: "variant", header: "Variant", value: (r) => r.variant, cell: (r) => <span className="font-semibold">{humanize(r.variant)}</span> },
          { key: "length", header: "Length", value: (r) => r.length, cell: (r) => humanize(r.length) },
          { key: "applications", header: "Applications", value: (r) => r.applications, align: "right", cell: (r) => <span className="num">{fmtNumber(r.applications)}</span> },
          { key: "submitted", header: "Submitted", value: (r) => r.submitted, align: "right", cell: (r) => <span className="num">{fmtNumber(r.submitted)}</span> },
          { key: "response", header: "Response rate", value: (r) => (r.response_rate as Rec | undefined)?.value, cell: (r) => <Rate rate={r.response_rate as Rec} /> },
          { key: "interview", header: "Interview rate", value: (r) => (r.interview_rate as Rec | undefined)?.value, cell: (r) => <Rate rate={r.interview_rate as Rec} /> },
        ]}
      />
      <Notice tone="neutral" className="mt-3">
        A variant with a higher rate over a handful of applications is not evidence that it works better. No selection by an employer&apos;s screening system is promised or implied.
      </Notice>
    </Section>
  );
}

function TimeSaved({ d }: { d: Rec }) {
  const items = (d.items ?? []) as Rec[];
  const [edit, setEdit] = useState<Record<string, string>>({});
  const save = useAct(
    () => {
      const minutes: Record<string, number> = {};
      for (const [task, v] of Object.entries(edit)) {
        const n = Number(v);
        if (v.trim() !== "" && Number.isFinite(n) && n >= 0) minutes[task] = n;
      }
      return api.put("/analytics/time-saved/assumptions", { minutes });
    },
    { success: "Assumptions saved. The estimate uses them from now on.", onDone: () => setEdit({}) },
  );
  return (
    <Section title="Estimated time saved" lead={d.method}>
      <div className="mb-4 grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-3" data-testid="time-saved-total">
        <Stat label="Estimated hours" value={fmtNumber(d.estimated_hours, 1)} note="An estimate, not a measurement" />
        <Stat label="Estimated minutes" value={fmtNumber(d.estimated_minutes)} />
        <Stat label="Completed items counted" value={fmtNumber((d.sample as Rec | undefined)?.completed_items)} />
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm" data-testid="time-saved-items">
          <thead>
            <tr className="border-b border-rule text-xs text-ink-2">
              <th className="px-2 py-1 font-semibold">Task</th>
              <th className="px-2 py-1 text-right font-semibold">Completed</th>
              <th className="px-2 py-1 font-semibold">Minutes each, by hand (your assumption)</th>
              <th className="px-2 py-1 text-right font-semibold">Estimated minutes</th>
            </tr>
          </thead>
          <tbody>
            {items.map((it) => (
              <tr key={it.task} className="border-b border-rule last:border-0">
                <td className="px-2 py-1.5 font-semibold">{it.label}</td>
                <td className="num px-2 py-1.5 text-right">{fmtNumber(it.completed)}</td>
                <td className="px-2 py-1.5">
                  <span className="flex flex-wrap items-center gap-2">
                    <Input
                      aria-label={`Minutes by hand for ${it.label}`}
                      className="h-8 w-24"
                      inputMode="decimal"
                      value={edit[it.task] ?? String(it.assumed_manual_minutes_each)}
                      onChange={(e) => setEdit({ ...edit, [it.task]: e.target.value })}
                      data-testid={`assumption-${it.task}`}
                    />
                    <span className="text-xs text-ink-2">
                      default {fmtNumber(it.default_minutes_each, 1)}
                      {it.customised ? ", changed by you" : ""}
                    </span>
                  </span>
                </td>
                <td className="num px-2 py-1.5 text-right">{fmtNumber(it.estimated_minutes)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button variant="primary" onClick={() => save.mutate()} busy={save.isPending} disabled={Object.keys(edit).length === 0} data-testid="assumptions-save">
          Save assumptions
        </Button>
        {Object.keys(edit).length ? (
          <Button variant="ghost" onClick={() => setEdit({})}>
            Discard changes
          </Button>
        ) : null}
      </div>
    </Section>
  );
}

function Exports({ since, until }: { since: string; until: string }) {
  const q = useGet<Rec>("/reports", undefined, { staleTime: 600_000 });
  const download = useDownload();
  return (
    <Section title="Download a report" lead="Each report is built from your actual records for the period chosen above. Excel and CSV hold the rows; PDF is a printable summary.">
      <QueryState query={q} what="The list of reports">
        {(d) => (
          <ul className="flex flex-col gap-2" data-testid="report-exports">
            {((d.reports ?? []) as string[]).map((r) => (
              <li key={r} className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-rule bg-surface px-4 py-3" data-testid={`report-${r}`}>
                <div className="min-w-0">
                  <p className="font-semibold">{humanize(r)}</p>
                  <p className="text-sm text-ink-2">{REPORT_TEXT[r] ?? ""}</p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {((d.formats ?? []) as string[]).map((f) => {
                    const busy = download.isPending && download.variables?.opts?.path?.report === r && download.variables?.opts?.query?.format === f;
                    return (
                      <Button
                        key={f}
                        size="sm"
                        busy={busy}
                        onClick={() => download.mutate({ path: "/reports/{report}/export", opts: { path: { report: r }, query: { format: f, since: since || undefined, until: until || undefined } }, name: `${r}.${f}` })}
                        data-testid={`export-${r}-${f}`}
                      >
                        {humanize(f)}
                      </Button>
                    );
                  })}
                </div>
              </li>
            ))}
          </ul>
        )}
      </QueryState>
    </Section>
  );
}

export default function ReportsPage() {
  const [tab, setTab] = useTabParam("funnel", TABS);
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const invalid = Boolean(since && until && since > until);
  const q = useGet<Rec>("/analytics/overview", { query: { since: since || undefined, until: until || undefined } }, { enabled: !invalid });
  const part = (key: string, render: (d: Rec) => ReactNode) =>
    invalid ? null : (
      <QueryState query={q} what="The report">
        {(d) => render((d[key] ?? {}) as Rec)}
      </QueryState>
    );
  return (
    <>
      <PageHeader title="Reports" lead="Counts and rates from your own records, each with its denominator and how it is counted. Nothing here predicts an outcome." />
      <div className="mb-5 flex flex-wrap items-end gap-4" data-testid="report-period">
        <Field label="From" optional className="w-44">{(p) => <Input {...p} type="date" value={since} max={until || undefined} onChange={(e) => setSince(e.target.value)} data-testid="report-since" />}</Field>
        <Field label="To" optional className="w-44" error={invalid ? "Must not be before the first date." : null}>{(p) => <Input {...p} type="date" value={until} min={since || undefined} onChange={(e) => setUntil(e.target.value)} data-testid="report-until" />}</Field>
        {since || until ? (
          <Button
            variant="ghost"
            onClick={() => {
              setSince("");
              setUntil("");
            }}
            data-testid="report-clear"
          >
            All time
          </Button>
        ) : (
          <p className="pb-2 text-sm text-ink-2">Showing all time.</p>
        )}
      </div>
      <Tabs
        label="Reports"
        value={tab}
        onValueChange={setTab}
        tabs={[
          { value: "funnel", label: "Funnel", content: part("funnel", (d) => <Funnel d={d} />) },
          { value: "trends", label: "Trends", content: part("trends", (d) => <Trends d={d} />) },
          { value: "resumes", label: "Resume performance", content: part("resume_performance", (d) => <Resumes d={d} />) },
          { value: "time", label: "Time saved", content: part("time_saved", (d) => <TimeSaved d={d} />) },
          { value: "exports", label: "Downloads", content: <Exports since={invalid ? "" : since} until={invalid ? "" : until} /> },
        ]}
      />
      <p className="mt-6 text-sm text-ink-2">
        Skill demand is under <Link href="/salary?tab=skills">Salary and skills</Link>; model costs are under <Link href="/costs">Costs</Link>.
      </p>
    </>
  );
}
