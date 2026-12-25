"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Badge, Notice, QueryState, Status } from "@/components/ui/feedback";
import { KeyValue, PageHeader, Panel, Section } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { ScoreBreakdown } from "@/features/jobs/score";
import { fmtDate, fmtDateTime, fmtRange, humanize, plural, type Rec } from "@/lib/utils";

export default function JobPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const q = useGet<Rec>("/jobs/{job_id}", { path: { job_id: id } });
  const save = useAct((saved: boolean) => api.post("/jobs/{job_id}/save", undefined, { path: { job_id: id }, query: { saved } }));
  const setStatus = useAct((status: string) => api.post("/jobs/{job_id}/status/{status}", undefined, { path: { job_id: id, status } }), { success: (_r, s) => (s === "archived" ? "Posting archived." : "Posting restored.") });
  const rescore = useAct(() => api.post("/jobs/{job_id}/score", undefined, { path: { job_id: id } }), { success: "Scored again." });
  const start = useAct(() => api.post<Rec>("/applications", { job_id: id }), { success: "Application started.", onDone: (r) => router.push(`/applications/${r.id}`) });
  return (
    <QueryState query={q} what="This posting" lines={8}>
      {(j) => (
        <>
          <p className="mb-2 text-sm">
            <Link href="/jobs">Discovery and saved jobs</Link>
          </p>
          <PageHeader
            title={j.title}
            lead={`${j.employer}${j.location ? `, ${j.location}` : ""}`}
            actions={
              <>
                <Button aria-pressed={j.saved} onClick={() => save.mutate(!j.saved)} data-testid="job-save">
                  {j.saved ? "Saved" : "Save"}
                </Button>
                <Button onClick={() => rescore.mutate()} busy={rescore.isPending}>
                  Score again
                </Button>
                <Button onClick={() => setStatus.mutate(j.status === "archived" ? "active" : "archived")} busy={setStatus.isPending}>
                  {j.status === "archived" ? "Restore" : "Archive"}
                </Button>
                {j.application ? (
                  <LinkButton variant="primary" href={`/applications/${j.application.id}`}>
                    Open application
                  </LinkButton>
                ) : (
                  <Button variant="primary" onClick={() => start.mutate()} busy={start.isPending} data-testid="job-apply">
                    Start application
                  </Button>
                )}
              </>
            }
          />

          {(j.injection_flags as unknown[]).length > 0 ? (
            <Notice tone="alert" className="mb-6" title="This posting contains text that tries to give instructions">
              It is treated as plain text. Nothing in a posting can change your facts, grant permissions or trigger an action. Flagged: {(j.injection_flags as unknown[]).map((x) => (typeof x === "string" ? x : ((x as Rec).pattern ?? (x as Rec).kind ?? "instruction-like text"))).join(", ")}.
            </Notice>
          ) : null}

          <Panel className="mb-8">
            <KeyValue
              columns={3}
              items={[
                ["Listing", <Status key="s" value={j.status} />],
                ["Work mode", j.work_mode ? humanize(j.work_mode) : "Not stated"],
                ["Seniority", j.seniority ? humanize(j.seniority) : "Not stated"],
                ["Compensation", j.salary ? fmtRange(j.salary.min, j.salary.max, j.salary.currency, j.salary.period) : "Not stated"],
                ["Industry", j.industry ? humanize(j.industry) : "Not stated"],
                ["Employment type", j.employment_type ? humanize(j.employment_type) : "Not stated"],
                ["Posted", `${fmtDate(j.posted_at)} (${plural(j.age_days, "day")} ago)`],
                ["First seen", fmtDateTime(j.first_seen_at)],
                ["Seen in", (j.sources as Rec[]).map((s) => `${humanize(s.source_key)}${s.source_job_id ? ` (${s.source_job_id})` : ""}`).join(", ") || humanize(j.source)],
              ]}
            />
            {j.url ? (
              <p className="mt-3 text-sm">
                <a href={j.url} target="_blank" rel="noreferrer noopener">
                  Open the original posting
                </a>
              </p>
            ) : null}
          </Panel>

          <Section title="Fit with your verified facts" id="fit">
            {j.score ? <ScoreBreakdown score={j.score} /> : <Notice tone="caution" title="Not scored yet">Verify facts in your profile, then choose Score again.</Notice>}
          </Section>

          <Section title="Requirements read from the posting" id="requirements" lead="Each requirement keeps the sentence it was read from, so you can check the reading.">
            <DataTable
              testId="requirements"
              rows={(j.requirements ?? []) as Rec[]}
              rowKey={(r) => `${r.category}:${r.key}:${r.importance}`}
              caption="Requirements parsed from the job description"
              searchLabel="Search requirements"
              emptyTitle="No requirements could be read"
              emptyHint="The description may be too short. Paste the full text to improve the reading."
              initialSort={{ key: "importance", dir: "asc" }}
              columns={[
                { key: "text", header: "Requirement", value: (r) => r.text, cell: (r) => <span className="font-semibold">{r.text}</span> },
                { key: "category", header: "Category", value: (r) => humanize(r.category), cell: (r) => humanize(r.category) },
                { key: "importance", header: "Importance", value: (r) => (r.importance === "must" ? "1 must" : r.importance === "preferred" ? "2 preferred" : `3 ${r.importance}`), cell: (r) => <Badge tone={r.importance === "must" ? "alert" : "neutral"}>{r.importance === "must" ? "Required" : humanize(r.importance)}</Badge> },
                { key: "excerpt", header: "Where it says so", value: (r) => r.source_excerpt, cell: (r) => <span className="text-ink-2 italic">{r.source_excerpt}</span>, wide: true },
              ]}
            />
          </Section>

          <Section title="Description" id="description" lead={`Revision ${j.jd_revision?.revision_no ?? 1} of ${(j.revisions as unknown[]).length}. Earlier revisions are kept so an application always refers to the text it was written for.`}>
            <pre className="max-h-[32rem] overflow-auto rounded-md border border-rule bg-surface p-4 font-sans text-sm whitespace-pre-wrap">{j.description}</pre>
            {(j.revisions as Rec[]).length > 1 ? (
              <ul className="mt-3 flex flex-col gap-1 text-sm">
                {(j.revisions as Rec[]).map((r) => (
                  <li key={r.id}>
                    Revision {r.revision_no}, {fmtDateTime(r.created_at)}
                    {Object.keys(r.diff_from_prev ?? {}).length ? `: changed ${Object.keys(r.diff_from_prev).map(humanize).join(", ").toLowerCase()}` : ""}
                  </li>
                ))}
              </ul>
            ) : null}
          </Section>
        </>
      )}
    </QueryState>
  );
}
