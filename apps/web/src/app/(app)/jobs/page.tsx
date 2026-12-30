"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Dialog, Tabs } from "@/components/ui/dialog";
import { Badge, EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, FilterSelect, Input, Textarea } from "@/components/ui/form";
import { PageHeader, Strip } from "@/components/ui/layout";
import { ScoreCell, SCORE_LABEL } from "@/features/jobs/score";
import { fmtRange, humanize, plural, type Rec } from "@/lib/utils";

const PAGE = 25;

function ImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const [tab, setTab] = useState("paste");
  const [paste, setPaste] = useState({ description: "", title: "", employer: "", location: "", url: "" });
  const [alert, setAlert] = useState({ subject: "", body: "", sender: "" });
  const [fileName, setFileName] = useState<string | null>(null);
  const [result, setResult] = useState<Rec | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const opts = { success: "Import finished.", onDone: (r: Rec) => setResult(r) };
  const doPaste = useAct(() => api.post<Rec>("/jobs/import/text", { description: paste.description, title: paste.title || null, employer: paste.employer || null, location: paste.location || null, url: paste.url || null }), opts);
  const doAlert = useAct(() => api.post<Rec>("/jobs/import/alert", alert), opts);
  const doFile = useAct(() => {
    const f = fileRef.current?.files?.[0];
    if (!f) return Promise.reject(new Error("Choose a file first."));
    const form = new FormData();
    form.append("file", f);
    return api.upload<Rec>("/jobs/import/file", form);
  }, opts);
  return (
    <Dialog wide open={open} onOpenChange={onOpenChange} title="Add postings" description="Postings come from sources you are allowed to use: text you paste, your own alert e-mails, a spreadsheet you export. Nothing is fetched from sites that do not permit it.">
      {result ? (
        <Notice tone="terrain" className="mb-4" title="Imported">
          {["created", "updated", "revised", "duplicates", "unchanged"].filter((k) => result[k] !== undefined).map((k) => `${result[k]} ${k}`).join(", ") || "Done."}
          {Array.isArray(result.row_errors) && result.row_errors.length ? ` ${result.row_errors.length} rows were skipped: ${(result.row_errors as unknown[]).slice(0, 3).map((e) => (typeof e === "string" ? e : JSON.stringify(e))).join("; ")}` : ""}
          {result.id ? (
            <>
              {" "}
              <Link href={`/jobs/${result.id}`}>Open the posting</Link>
            </>
          ) : null}
        </Notice>
      ) : null}
      <Tabs
        label="Ways to add postings"
        value={tab}
        onValueChange={setTab}
        tabs={[
          {
            value: "paste",
            label: "Paste a description",
            content: (
              <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); doPaste.mutate(); }}>
                <Field label="Job description" hint="At least a few lines. Instructions hidden in a posting are treated as text, never followed.">
                  {(p) => <Textarea {...p} rows={8} value={paste.description} onChange={(e) => setPaste({ ...paste, description: e.target.value })} data-testid="import-description" />}
                </Field>
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label="Title" optional>{(p) => <Input {...p} value={paste.title} onChange={(e) => setPaste({ ...paste, title: e.target.value })} />}</Field>
                  <Field label="Employer" optional>{(p) => <Input {...p} value={paste.employer} onChange={(e) => setPaste({ ...paste, employer: e.target.value })} />}</Field>
                  <Field label="Location" optional>{(p) => <Input {...p} value={paste.location} onChange={(e) => setPaste({ ...paste, location: e.target.value })} />}</Field>
                  <Field label="Link to the posting" optional>{(p) => <Input {...p} type="url" value={paste.url} onChange={(e) => setPaste({ ...paste, url: e.target.value })} />}</Field>
                </div>
                <div className="flex justify-end">
                  <Button type="submit" variant="primary" busy={doPaste.isPending} disabled={paste.description.trim().length < 20} data-testid="import-paste">
                    Add posting
                  </Button>
                </div>
              </form>
            ),
          },
          {
            value: "alert",
            label: "Paste an alert e-mail",
            content: (
              <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); doAlert.mutate(); }}>
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label="Subject" optional>{(p) => <Input {...p} value={alert.subject} onChange={(e) => setAlert({ ...alert, subject: e.target.value })} />}</Field>
                  <Field label="Sender" optional>{(p) => <Input {...p} value={alert.sender} onChange={(e) => setAlert({ ...alert, sender: e.target.value })} />}</Field>
                </div>
                <Field label="Body of your job alert e-mail">{(p) => <Textarea {...p} rows={8} value={alert.body} onChange={(e) => setAlert({ ...alert, body: e.target.value })} />}</Field>
                <div className="flex justify-end">
                  <Button type="submit" variant="primary" busy={doAlert.isPending} disabled={alert.body.trim().length < 10}>
                    Read postings from it
                  </Button>
                </div>
              </form>
            ),
          },
          {
            value: "file",
            label: "Upload a spreadsheet",
            content: (
              <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); doFile.mutate(); }}>
                <Field label="CSV or Excel file" hint="Up to 5 MB. Columns: title, employer, location, description, url.">
                  {(p) => <Input {...p} ref={fileRef} type="file" accept=".csv,.xlsx" className="h-auto py-1.5" onChange={(e) => setFileName(e.target.files?.[0]?.name ?? null)} />}
                </Field>
                <div className="flex justify-end">
                  <Button type="submit" variant="primary" busy={doFile.isPending} disabled={!fileName}>
                    Import rows
                  </Button>
                </div>
              </form>
            ),
          },
        ]}
      />
    </Dialog>
  );
}

export default function JobsPage() {
  const router = useRouter();
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [f, setF] = useState({ band: "", eligibility: "", work_mode: "", status: "active", sort: "score", saved: false, exclude_applied: false });
  const [offset, setOffset] = useState(0);
  const [importing, setImporting] = useState(false);
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(q.trim()), 300);
    return () => window.clearTimeout(t);
  }, [q]);
  useEffect(() => setOffset(0), [debounced, f]);

  const jobs = useGet<{ total: number; items: Rec[] }>("/jobs", {
    query: { q: debounced || undefined, band: f.band || undefined, eligibility: f.eligibility || undefined, work_mode: f.work_mode || undefined, status: f.status || undefined, sort: f.sort, saved: f.saved ? true : undefined, exclude_applied: f.exclude_applied ? true : undefined, limit: PAGE, offset },
  });
  const save = useAct((a: { id: string; saved: boolean }) => api.post("/jobs/{job_id}/save", undefined, { path: { job_id: a.id }, query: { saved: a.saved } }));
  const start = useAct((jobId: string) => api.post<Rec>("/applications", { job_id: jobId }), { success: "Application started.", onDone: (r) => router.push(`/applications/${r.id}`) });
  const rescore = useAct(() => api.post<Rec>("/jobs/rescore"), { success: (r) => `Scored again: ${Object.entries(r).map(([k, v]) => `${v} ${humanize(k).toLowerCase()}`).join(", ")}.` });
  const set = (patch: Partial<typeof f>) => setF((x) => ({ ...x, ...patch }));
  const filtered = Boolean(debounced || f.band || f.eligibility || f.work_mode || f.saved || f.exclude_applied || f.status !== "active");

  return (
    <>
      <PageHeader
        title="Discovery and saved jobs"
        lead={`Postings from your permitted sources, ordered by fit with your verified facts. The score is ${SCORE_LABEL.toLowerCase()}.`}
        actions={
          <>
            <Button onClick={() => rescore.mutate()} busy={rescore.isPending} data-testid="jobs-rescore">
              Score again
            </Button>
            <LinkButton href="/integrations">Sources</LinkButton>
            <Button variant="primary" onClick={() => setImporting(true)} data-testid="jobs-import">
              Add postings
            </Button>
          </>
        }
      />
      <div className="mb-4 flex flex-wrap items-end gap-3" role="search" aria-label="Filter postings">
        <Field label="Search title, employer or description" className="min-w-64 flex-1">
          {(p) => <Input {...p} type="search" value={q} onChange={(e) => setQ(e.target.value)} className="h-9 text-sm" data-testid="jobs-search" />}
        </Field>
        <FilterSelect label="Band" value={f.band} onChange={(v) => set({ band: v })} testId="jobs-band" options={["highest", "high", "review", "low", "archive"].map((b) => ({ value: b, label: humanize(b) }))} />
        <FilterSelect label="Hard requirements" value={f.eligibility} onChange={(v) => set({ eligibility: v })} testId="jobs-eligibility" options={[{ value: "eligible", label: "Passes" }, { value: "unknown", label: "Unknown" }, { value: "ineligible", label: "Fails" }]} />
        <FilterSelect label="Work mode" value={f.work_mode} onChange={(v) => set({ work_mode: v })} testId="jobs-mode" options={["onsite", "hybrid", "remote"].map((b) => ({ value: b, label: humanize(b) }))} />
        <FilterSelect label="Listing" value={f.status} onChange={(v) => set({ status: v })} all="Any" testId="jobs-status" options={[{ value: "active", label: "Active" }, { value: "archived", label: "Archived" }, { value: "expired", label: "Expired" }]} />
        <FilterSelect label="Order by" value={f.sort} onChange={(v) => set({ sort: v })} all={null} testId="jobs-sort" options={[{ value: "score", label: "Relevance" }, { value: "posted", label: "Newest" }, { value: "title", label: "Title" }, { value: "employer", label: "Employer" }]} />
        <Checkbox label="Saved only" checked={f.saved} onChange={(e) => set({ saved: e.target.checked })} data-testid="jobs-saved" className="pb-2" />
        <Checkbox label="Hide applied" checked={f.exclude_applied} onChange={(e) => set({ exclude_applied: e.target.checked })} className="pb-2" />
      </div>

      <QueryState
        query={jobs}
        what="Postings"
        lines={6}
        isEmpty={(d) => d.items.length === 0}
        empty={
          filtered ? (
            <EmptyState title="No postings match these filters">Clear a filter or search for something broader.</EmptyState>
          ) : (
            <EmptyState title="No postings yet" action={<Button variant="primary" onClick={() => setImporting(true)}>Add postings</Button>}>
              Paste a job description, forward a job alert or connect an employer&apos;s public job feed under Integrations.
            </EmptyState>
          )
        }
      >
        {(d) => (
          <>
            <p className="mb-2 text-xs text-ink-2" data-testid="jobs-total">
              {plural(d.total, "posting")}, showing {offset + 1} to {offset + d.items.length}
            </p>
            <ul className="flex flex-col gap-2" data-testid="jobs-list">
              {d.items.map((j) => (
                <Strip as="li" key={j.id} tone={j.match?.eligibility === "ineligible" ? "alert" : j.application ? "terrain" : j.saved ? "airway" : "neutral"} data-testid="job-row">
                  <div className="grid gap-x-6 gap-y-3 md:grid-cols-[minmax(0,1fr)_14rem_auto] md:items-center">
                    <div className="min-w-0">
                      <p className="font-semibold">
                        <Link href={`/jobs/${j.id}`} data-testid="job-link">
                          {j.title}
                        </Link>
                      </p>
                      <p className="text-sm text-ink-2">
                        {j.employer}
                        {j.location ? `, ${j.location}` : ""}
                      </p>
                      <p className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-ink-2">
                        {j.role_fit === 2 ? <Badge tone="terrain">Your target role</Badge> : j.role_fit === 0 ? <Badge tone="caution">Different field</Badge> : null}
                        {j.work_mode ? <Badge>{humanize(j.work_mode)}</Badge> : null}
                        {j.seniority ? <Badge>{humanize(j.seniority)}</Badge> : null}
                        <Badge>Source: {humanize(j.source)}</Badge>
                        <span>{j.age_days === 0 ? "Posted today" : `Posted ${plural(j.age_days, "day")} ago`}</span>
                        {j.salary ? <span>{fmtRange(j.salary.min, j.salary.max, j.salary.currency, j.salary.period)}</span> : null}
                        {j.jd_revision?.injection_flags > 0 ? <Badge tone="alert">Contains text that tries to give instructions</Badge> : null}
                        {j.status !== "active" ? <Status value={j.status} /> : null}
                      </p>
                    </div>
                    <ScoreCell match={j.match} />
                    <div className="flex flex-wrap gap-1.5 md:justify-end">
                      <Button size="sm" variant="ghost" aria-pressed={j.saved} onClick={() => save.mutate({ id: j.id, saved: !j.saved })} data-testid="job-save">
                        {j.saved ? "Saved" : "Save"}
                      </Button>
                      {j.application ? (
                        <LinkButton size="sm" href={`/applications/${j.application.id}`}>
                          Application: {humanize(j.application.status).toLowerCase()}
                        </LinkButton>
                      ) : (
                        <Button size="sm" variant="primary" busy={start.isPending && start.variables === j.id} onClick={() => start.mutate(j.id)} data-testid="job-apply">
                          Start application
                        </Button>
                      )}
                    </div>
                  </div>
                </Strip>
              ))}
            </ul>
            <div className="mt-4 flex items-center gap-2">
              <Button size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
                Previous
              </Button>
              <Button size="sm" disabled={offset + d.items.length >= d.total} onClick={() => setOffset(offset + PAGE)}>
                Next
              </Button>
            </div>
          </>
        )}
      </QueryState>
      <ImportDialog open={importing} onOpenChange={setImporting} />
    </>
  );
}
