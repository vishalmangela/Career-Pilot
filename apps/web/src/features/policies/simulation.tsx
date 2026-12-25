"use client";

import Link from "next/link";
import { Badge, Notice } from "@/components/ui/feedback";
import { Stat } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDateTime, fmtNumber, humanize, type Rec } from "@/lib/utils";
import { actionText } from "./model";

/**
 * What a policy would do if it ran now: every record it would touch and every external action it would
 * request. Computed by the server against current postings; nothing here has happened.
 */
export function Simulation({ sim, automatic }: { sim: Rec; automatic: string[] }) {
  const affected = (sim.affected ?? []) as Rec[];
  const planned = (sim.planned ?? []) as Rec[];
  const external = (sim.external_actions ?? []) as Rec[];
  const excluded = (sim.excluded ?? []) as Rec[];
  const caps = (sim.caps ?? {}) as Rec;
  const unattended = external.filter((p) => !p.needs_approval && !p.blocked_by);
  return (
    <div className="flex flex-col gap-5" data-testid="simulation">
      <p className="text-sm text-ink-2">
        Simulated {fmtDateTime(sim.evaluated_at)} against your current postings. Nothing was changed or sent. Policy fingerprint <code className="text-xs">{String(sim.policy_digest ?? "").slice(0, 12)}</code>.
      </p>
      <p data-testid="simulation-summary">{sim.summary}</p>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Postings considered" value={fmtNumber(sim.jobs_considered)} />
        <Stat label="Postings matched" value={fmtNumber(sim.jobs_matched)} />
        <Stat label="External actions" value={fmtNumber(external.length)} tone={external.length ? "clearance" : undefined} note={external.length ? `${unattended.length} without asking each time` : "None would be requested"} />
        <Stat label="Left today after this run" value={`${caps.applications_remaining_after ?? "?"} applications, ${caps.emails_remaining_after ?? "?"} e-mails`} note={`Limits: ${caps.applications_per_day} and ${caps.emails_per_day} a day`} />
      </div>

      {automatic.length ? (
        <Notice tone="alert" title="This policy would act without asking you each time" >
          <span data-testid="automatic-external">{automatic.map(actionText).join(", ")}.</span> Every item below marked &quot;without asking&quot; would go out on its own once the policy is enabled, inside the daily limits. Enabling needs your explicit acknowledgement.
        </Notice>
      ) : (
        <Notice tone="terrain" title="Nothing leaves without your approval">
          Any e-mail or submission this policy prepares waits for you to approve the exact recipient, text and files.
        </Notice>
      )}

      <div>
        <h3 className="mb-2 text-base">External actions it would request</h3>
        <DataTable
          testId="simulation-external"
          rows={external}
          rowKey={(r) => `${r.job_id}-${r.branch}-${r.action}`}
          caption="External actions the policy would request"
          searchable={false}
          emptyTitle="No external action"
          emptyHint="This policy would not send or submit anything on this run."
          columns={[
            { key: "action", header: "Action", cell: (r) => <Badge tone="clearance">{actionText(r.action)}</Badge> },
            { key: "job", header: "For", cell: (r) => <Link href={`/jobs/${r.job_id}`}>{r.title}, {r.employer}</Link> },
            { key: "how", header: "How", cell: (r) => (r.blocked_by ? <Badge tone="alert">Blocked: {r.blocked_by}</Badge> : r.needs_approval ? <Badge tone="clearance">Waits for your approval</Badge> : <Badge tone="alert">Without asking</Badge>) },
          ]}
        />
      </div>

      <div>
        <h3 className="mb-2 text-base">Records it would touch</h3>
        <DataTable
          testId="simulation-affected"
          rows={affected}
          rowKey={(r) => r.job_id}
          caption="Postings the policy would act on"
          searchLabel="Search affected postings"
          emptyTitle="No posting matches"
          emptyHint="With your current postings this policy would do nothing."
          columns={[
            { key: "title", header: "Posting", value: (r) => `${r.title} ${r.employer}`, cell: (r) => <Link href={`/jobs/${r.job_id}`}>{r.title}, {r.employer}</Link> },
            { key: "score", header: "Internal relevance", value: (r) => r.score, align: "right", cell: (r) => <span className="num">{fmtNumber(r.score, 0)}</span> },
            { key: "elig", header: "Eligibility", value: (r) => r.eligibility, cell: (r) => humanize(r.eligibility), wide: true },
            { key: "actions", header: "What would happen", cell: (r) => (r.actions as string[]).map(actionText).join(", ") },
          ]}
        />
      </div>

      {excluded.length ? (
        <details>
          <summary className="cursor-pointer text-sm font-semibold">
            {excluded.length} posting{excluded.length === 1 ? "" : "s"} left out, with the reason
          </summary>
          <ul className="mt-2 flex flex-col gap-1 text-sm" data-testid="simulation-excluded">
            {excluded.map((e) => (
              <li key={e.job_id}>
                <Link href={`/jobs/${e.job_id}`}>{e.title}, {e.employer}</Link>: {(e.reasons as string[]).join("; ")}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {planned.length ? (
        <details>
          <summary className="cursor-pointer text-sm font-semibold">All {planned.length} planned steps in order</summary>
          <ol className="mt-2 list-decimal pl-6 text-sm">
            {planned.map((p, i) => (
              <li key={i}>
                {actionText(p.action)} for {p.title}, {p.employer} (branch {p.branch}){p.external ? (p.blocked_by ? `, blocked: ${p.blocked_by}` : p.needs_approval ? ", waits for approval" : ", without asking") : ""}
              </li>
            ))}
          </ol>
        </details>
      ) : null}

      {((sim.next_runs ?? []) as string[]).length ? <p className="text-sm text-ink-2">Next scheduled runs: {(sim.next_runs as string[]).map((t) => fmtDateTime(t)).join("; ")}.</p> : null}
    </div>
  );
}

export function RunResult({ run }: { run: Rec }) {
  const steps = (run.steps ?? []) as Rec[];
  return (
    <div data-testid="run-result">
      <p className="text-sm">
        {run.dry_run ? "Dry run" : "Run"} {humanize(run.status).toLowerCase()} {fmtDateTime(run.ended_at ?? run.started_at)}: {run.jobs_done} of {run.jobs_planned} posting{run.jobs_planned === 1 ? "" : "s"} processed
        {run.summary?.outcomes ? ` (${Object.entries(run.summary.outcomes as Rec).map(([k, v]) => `${v} ${humanize(k).toLowerCase()}`).join(", ")})` : ""}
        {run.summary?.halted ? `. Halted: ${run.summary.halted}` : ""}
        {run.error ? `. Problem: ${run.error}` : ""}.
      </p>
      {run.dry_run ? <p className="text-sm text-ink-2">A dry run records what would happen and changes nothing.</p> : null}
      {steps.length ? (
        <ul className="mt-2 flex flex-col gap-1 text-sm">
          {steps.map((s, i) => (
            <li key={i} className="rounded-sm border border-rule px-2 py-1">
              <span className="font-semibold">{s.title}</span>, {s.employer}:{" "}
              {((s.actions ?? []) as Rec[]).map((a, j) => (
                <span key={j}>
                  {j ? ", " : ""}
                  {actionText(a.action).toLowerCase()} <span className={a.external ? "text-clearance" : "text-ink-2"}>({humanize(a.outcome).toLowerCase()}{a.reason ? `: ${a.reason}` : ""})</span>
                </span>
              ))}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
