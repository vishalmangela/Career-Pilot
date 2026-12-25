"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { HBars } from "@/components/ui/chart";
import { Dialog, Tabs } from "@/components/ui/dialog";
import { Badge, EmptyState, Notice, QueryState } from "@/components/ui/feedback";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { PageHeader, Section } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDate, fmtPct, fmtRange, humanize, type Rec } from "@/lib/utils";

function AddObservation({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const blank = { role: "", location: "", employer: "", currency: "INR", period: "year", low: "", median: "", high: "", source: "", source_url: "", as_of: new Date().toISOString().slice(0, 10), notes: "" };
  const [f, setF] = useState(blank);
  const num = (v: string) => (v.trim() === "" ? null : Number(v));
  const save = useAct(
    () => api.post("/salary", { ...f, location: f.location || null, employer: f.employer || null, source_url: f.source_url || null, low: num(f.low), median: num(f.median), high: num(f.high) }),
    {
      success: "Observation added.",
      onDone: () => {
        setF(blank);
        onOpenChange(false);
      },
    },
  );
  const set = (k: keyof typeof blank) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => setF({ ...f, [k]: e.target.value });
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      wide
      title="Add a salary observation"
      description="One figure you saw somewhere, with where and when. Nothing is estimated or filled in for you."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} onClick={() => save.mutate()} disabled={!f.role || !f.source || !f.as_of} data-testid="salary-save">
            Add observation
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Role" className="sm:col-span-2">{(p) => <Input {...p} value={f.role} onChange={set("role")} data-testid="salary-role" />}</Field>
        <Field label="Location" optional>{(p) => <Input {...p} value={f.location} onChange={set("location")} />}</Field>
        <Field label="Employer" optional className="sm:col-span-2">{(p) => <Input {...p} value={f.employer} onChange={set("employer")} />}</Field>
        <Field label="Currency">{(p) => <Input {...p} value={f.currency} onChange={set("currency")} maxLength={3} />}</Field>
        <Field label="Low" optional>{(p) => <Input {...p} inputMode="decimal" value={f.low} onChange={set("low")} data-testid="salary-low" />}</Field>
        <Field label="Median" optional>{(p) => <Input {...p} inputMode="decimal" value={f.median} onChange={set("median")} />}</Field>
        <Field label="High" optional>{(p) => <Input {...p} inputMode="decimal" value={f.high} onChange={set("high")} data-testid="salary-high" />}</Field>
        <Field label="Per">
          {(p) => (
            <Select {...p} value={f.period} onChange={set("period")}>
              <option value="year">Year</option>
              <option value="month">Month</option>
              <option value="day">Day</option>
              <option value="hour">Hour</option>
            </Select>
          )}
        </Field>
        <Field label="Seen on">{(p) => <Input {...p} type="date" value={f.as_of} onChange={set("as_of")} />}</Field>
        <span />
        <Field label="Source" hint="Where the figure comes from: a posting, a survey, a recruiter." className="sm:col-span-3">{(p) => <Input {...p} value={f.source} onChange={set("source")} data-testid="salary-source" />}</Field>
        <Field label="Link to the source" optional className="sm:col-span-3">{(p) => <Input {...p} type="url" value={f.source_url} onChange={set("source_url")} />}</Field>
        <Field label="Notes" optional className="sm:col-span-3">{(p) => <Textarea {...p} rows={2} value={f.notes} onChange={set("notes")} />}</Field>
      </div>
    </Dialog>
  );
}

function Salary() {
  const q = useGet<Rec>("/salary");
  const [open, setOpen] = useState(false);
  const remove = useAct((id: string) => api.del("/salary/{datum_id}", { path: { datum_id: id } }), { success: "Observation removed." });
  return (
    <QueryState query={q} what="Salary observations">
      {(d) => (
        <>
          <Section title="By role" lead={d.method}>
            {(d.summary as Rec[]).length === 0 ? (
              <EmptyState title="No salary figure recorded yet">Figures stated in postings are collected automatically. You can add others with their source.</EmptyState>
            ) : (
              <DataTable
                testId="salary-summary"
                rows={d.summary as Rec[]}
                rowKey={(r) => `${r.role}-${r.currency}-${r.period}`}
                caption="Stated salary ranges by role"
                searchLabel="Search roles"
                emptyTitle="No role"
                columns={[
                  { key: "role", header: "Role", value: (r) => r.role, cell: (r) => <span className="font-semibold">{r.role}</span> },
                  { key: "range", header: "Lowest to highest stated", value: (r) => r.lowest_stated, cell: (r) => <span className="num">{fmtRange(r.lowest_stated, r.highest_stated, r.currency, r.period)}</span> },
                  { key: "mid", header: "Median of lows to median of highs", value: (r) => r.median_of_lows, cell: (r) => <span className="num">{fmtRange(r.median_of_lows, r.median_of_highs, r.currency, r.period)}</span>, wide: true },
                  {
                    key: "n",
                    header: "Observations",
                    value: (r) => r.observations,
                    align: "right",
                    cell: (r) => (
                      <span className="inline-flex items-center gap-2">
                        <span className="num">{r.observations}</span> {r.small_sample ? <Badge tone="caution">Small sample</Badge> : null}
                      </span>
                    ),
                  },
                  { key: "period", header: "Seen between", value: (r) => r.from, cell: (r) => `${fmtDate(r.from)} and ${fmtDate(r.to)}`, wide: true },
                ]}
              />
            )}
          </Section>
          <Section title="Every observation" lead="Each row is one figure from one source. Remove a row if its source turns out to be wrong.">
            <DataTable
              testId="salary"
              rows={d.observations as Rec[]}
              rowKey={(r) => r.id}
              caption="Salary observations"
              searchLabel="Search observations"
              emptyTitle="No observation yet"
              emptyHint="Add one with its source."
              initialSort={{ key: "as_of", dir: "desc" }}
              toolbar={
                <Button variant="primary" onClick={() => setOpen(true)} data-testid="salary-add">
                  Add an observation
                </Button>
              }
              columns={[
                { key: "role", header: "Role", value: (r) => r.role, cell: (r) => <span className="font-semibold">{r.role}</span> },
                { key: "employer", header: "Employer", value: (r) => r.employer, cell: (r) => r.employer ?? "Not stated", wide: true },
                { key: "location", header: "Location", value: (r) => r.location, cell: (r) => r.location ?? "Not stated", wide: true },
                { key: "range", header: "Range", value: (r) => r.low ?? r.median ?? r.high, cell: (r) => <span className="num">{fmtRange(r.low, r.high, r.currency, r.period)}{r.median ? `, median ${r.median.toLocaleString()}` : ""}</span> },
                {
                  key: "source",
                  header: "Source",
                  value: (r) => r.source,
                  cell: (r) =>
                    r.source_url ? (
                      <a href={r.source_url} target="_blank" rel="noreferrer noopener">
                        {r.source}
                      </a>
                    ) : (
                      r.source
                    ),
                },
                { key: "as_of", header: "Seen on", value: (r) => r.as_of, cell: (r) => fmtDate(r.as_of) },
                { key: "x", header: "Actions", cell: (r) => (r.kind === "posting" ? <span className="text-xs text-ink-2">From a posting</span> : <ConfirmButton label="Remove" confirmLabel="Remove observation" explain="This figure no longer counts in the summary." onConfirm={() => remove.mutate(r.id)} busy={remove.isPending} />) },
              ]}
            />
          </Section>
          <AddObservation open={open} onOpenChange={setOpen} />
        </>
      )}
    </QueryState>
  );
}

function Skills() {
  const q = useGet<Rec>("/analytics/skills");
  return (
    <QueryState query={q} what="Skill demand">
      {(d) => {
        const skills = (d.skills ?? []) as Rec[];
        const gaps = (d.gaps ?? []) as Rec[];
        return (
          <>
            {d.small_sample ? (
              <Notice tone="caution" className="mb-5" title={`Small sample: ${d.sample_size} posting${d.sample_size === 1 ? "" : "s"}`}>
                Shares below are counts over very few postings. Import more postings before reading a trend into them.
              </Notice>
            ) : null}
            <Section title="What your postings ask for" lead={d.method}>
              {skills.length === 0 ? (
                <EmptyState title="No posting to count yet">Import postings to see which skills they ask for.</EmptyState>
              ) : (
                <HBars
                  testId="skills-chart"
                  data={skills.slice(0, 20).map((s) => ({ ...s, label: humanize(s.skill), pct: Math.round(s.share_of_jobs * 1000) / 10 }))}
                  labelKey="label"
                  valueKey="pct"
                  valueLabel="Share of postings"
                  max={100}
                  format={(v) => `${v}%`}
                  colorFor={(r) => (r.gap ? "var(--caution)" : "var(--airway)")}
                  caption={`Share of your ${d.sample_size} active postings that name each skill (top ${Math.min(20, skills.length)}). Amber bars have no verified evidence in your profile.`}
                />
              )}
            </Section>
            <Section title="Gaps" lead="Skills that postings ask for and that no verified fact of yours shows. A gap is not a judgement of your ability: it may only mean the fact is not recorded or verified yet.">
              <DataTable
                testId="skill-gaps"
                rows={gaps}
                rowKey={(r) => r.skill}
                caption="Skill gaps"
                searchLabel="Search skills"
                emptyTitle="No gap found"
                emptyHint="Every skill your postings name has verified evidence in your profile."
                columns={[
                  { key: "skill", header: "Skill", value: (r) => r.skill, cell: (r) => <span className="font-semibold">{humanize(r.skill)}</span> },
                  { key: "cat", header: "Kind", value: (r) => r.category, cell: (r) => humanize(r.category), wide: true },
                  { key: "req", header: "Required in", value: (r) => r.required_in, align: "right", cell: (r) => <span className="num">{r.required_in}</span> },
                  { key: "pref", header: "Preferred in", value: (r) => r.preferred_in, align: "right", cell: (r) => <span className="num">{r.preferred_in}</span> },
                  { key: "share", header: "Share of postings", value: (r) => r.share_of_jobs, align: "right", cell: (r) => <span className="num">{fmtPct(r.share_of_jobs, 0)} ({r.jobs} of {d.sample_size})</span> },
                ]}
              />
            </Section>
          </>
        );
      }}
    </QueryState>
  );
}

export default function SalaryPage() {
  const [tab, setTab] = useState("salary");
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("tab") === "skills") setTab("skills");
  }, []);
  return (
    <>
      <PageHeader title="Salary and skills" lead="Salary figures exactly as stated by their sources, and the skills your postings ask for. No figure is estimated." />
      <Tabs
        label="Salary and skills"
        value={tab}
        onValueChange={setTab}
        tabs={[
          { value: "salary", label: "Salary", content: <Salary /> },
          { value: "skills", label: "Skills", content: <Skills /> },
        ]}
      />
    </>
  );
}
