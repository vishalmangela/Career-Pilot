"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { FilterSelect } from "@/components/ui/form";
import { KeyValue, PageHeader, Section } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { FollowUps } from "@/features/inbox/crm";
import { actionText, scheduleText, type Schedule } from "@/features/policies/model";
import { AutomationStatus } from "@/features/policies/status";
import { fmtDateTime, fmtNumber, humanize, relTime, type Rec } from "@/lib/utils";

const ENGINE_TEXT: Record<string, string> = { inline: "In the API process", temporal: "Durable workflow engine (Temporal)" };
const OUTCOME_TEXT: Record<string, string> = {
  would_do: "would be done", would_wait_for_approval: "would wait for your approval", done: "done", waiting_for_approval: "waiting for your approval",
  already_done: "already done earlier", gave_up: "gave up after retries", blocked: "blocked",
};

function outcomeSummary(r: Rec): string {
  if (r.error) return String(r.error);
  const o = (r.summary as Rec | null)?.outcomes as Rec | undefined;
  const parts = o ? Object.entries(o).map(([k, v]) => `${v} ${(OUTCOME_TEXT[k] ?? humanize(k)).toLowerCase()}`) : [];
  const halted = (r.summary as Rec | null)?.halted;
  return [parts.join(", "), halted ? `stopped early: ${halted}` : ""].filter(Boolean).join("; ");
}

function RunDialog({ id, policyName, onClose }: { id: string; policyName: string; onClose: () => void }) {
  const q = useGet<Rec>("/policy-runs/{run_id}", { path: { run_id: id } });
  return (
    <Dialog open wide onOpenChange={(o) => !o && onClose()} title={`Run of ${policyName}`} description="What the run did for each posting, in order. A dry run changes nothing.">
      <QueryState query={q} what="The run">
        {(r) => (
          <div data-testid="run-detail">
            <KeyValue
              columns={3}
              items={[
                ["Result", <Status key="s" value={r.status} />],
                ["Kind", r.dry_run ? "Dry run (nothing changed)" : humanize(r.trigger ?? "run")],
                ["Policy revision", r.revision_no ?? "not recorded"],
                ["Started", fmtDateTime(r.started_at)],
                ["Ended", r.ended_at ? fmtDateTime(r.ended_at) : "Still running"],
                ["Run by", ENGINE_TEXT[r.engine] ?? humanize(r.engine)],
                ["Postings", `${r.jobs_done} of ${r.jobs_planned}`],
                ["Resumed after an interruption", r.resumed ? `${r.resumed} time${r.resumed === 1 ? "" : "s"}` : "No"],
              ]}
            />
            {r.error ? (
              <Notice tone="alert" className="mt-3" title="The run ended with an error">
                {r.error}
              </Notice>
            ) : null}
            <h3 className="mt-4 mb-2 text-base">Postings</h3>
            {((r.steps ?? []) as Rec[]).length === 0 ? (
              <p className="text-sm text-ink-2">No posting was handled.</p>
            ) : (
              <ol className="flex flex-col gap-2">
                {(r.steps as Rec[]).map((s, i) => (
                  <li key={`${s.job_id}-${i}`} className="rounded-sm border border-rule bg-surface px-3 py-2 text-sm" data-testid="run-step">
                    <p className="font-semibold">
                      <Link href={`/jobs/${s.job_id}`}>{s.title}</Link>
                      <span className="font-normal text-ink-2">
                        , {s.employer}
                        {s.score !== null && s.score !== undefined ? `, relevance ${fmtNumber(s.score, 0)}` : ""}
                      </span>
                    </p>
                    {s.skipped ? <p className="text-ink-2">Skipped: {s.skipped}</p> : null}
                    {s.branch ? <p className="text-ink-2">Rule matched: {s.branch}</p> : null}
                    {((s.actions ?? []) as Rec[]).length ? (
                      <ul className="mt-1 list-disc pl-5">
                        {(s.actions as Rec[]).map((a, j) => (
                          <li key={j}>
                            {actionText(String(a.action))}: <span className={a.outcome === "blocked" || a.outcome === "gave_up" ? "text-alert" : ""}>{OUTCOME_TEXT[a.outcome] ?? humanize(a.outcome)}</span>
                            {a.external ? <Badge tone="caution" className="ml-1.5">External</Badge> : null}
                            {a.detail ? <span className="block text-xs break-words text-ink-2">{typeof a.detail === "string" ? a.detail : JSON.stringify(a.detail)}</span> : null}
                          </li>
                        ))}
                      </ul>
                    ) : null}
                    {s.halt ? <p className="text-alert">Stopped here: {s.halt}</p> : null}
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}
      </QueryState>
    </Dialog>
  );
}

function Schedules({ policies }: { policies: Rec[] }) {
  return (
    <DataTable
      testId="workflow-policies"
      rows={policies}
      rowKey={(r) => String(r.id)}
      caption="Policies and their schedules"
      searchLabel="Search policies"
      emptyTitle="No policy yet"
      emptyHint={<Link href="/policies">Write one in plain words</Link>}
      columns={[
        {
          key: "name",
          header: "Policy",
          value: (r) => `${r.name} ${r.description ?? ""}`,
          cell: (r) => (
            <>
              <Link className="font-semibold" href={`/policies/${r.id}`}>
                {r.name}
              </Link>
              {r.description ? <span className="block text-xs text-ink-2">{r.description}</span> : null}
            </>
          ),
        },
        { key: "state", header: "State", value: (r) => (r.enabled ? "on" : "off"), cell: (r) => <Badge tone={r.enabled ? "terrain" : "neutral"}>{r.enabled ? "On" : "Off"}</Badge> },
        { key: "schedule", header: "Runs", value: (r) => scheduleText(r.schedule as Schedule | null), cell: (r) => scheduleText(r.schedule as Schedule | null), wide: true },
        { key: "last", header: "Last run", value: (r) => r.last_run_at, cell: (r) => (r.last_run_at ? fmtDateTime(r.last_run_at) : "Never") },
        { key: "next", header: "Next run", value: (r) => r.next_run_at, cell: (r) => (r.enabled && r.next_run_at ? `${relTime(r.next_run_at)} (${fmtDateTime(r.next_run_at)})` : "Not scheduled") },
        {
          key: "external",
          header: "External actions without asking",
          value: (r) => ((r.automatic_external_actions ?? []) as string[]).join(" "),
          cell: (r) => (((r.automatic_external_actions ?? []) as string[]).length ? <Badge tone="caution">{(r.automatic_external_actions as string[]).map(actionText).join(", ")}</Badge> : "None: each one waits for approval"),
          wide: true,
        },
      ]}
    />
  );
}

export default function WorkflowsPage() {
  const status = useGet<Rec>("/automation/status", undefined, { refetchInterval: 30_000 });
  const policies = useGet<Rec>("/policies");
  const [policy, setPolicy] = useState("");
  const runs = useGet<Rec[]>("/policy-runs", { query: { policy_id: policy || undefined, limit: 100 } }, { refetchInterval: 30_000 });
  const [open, setOpen] = useState<Rec | null>(null);
  const [checked, setChecked] = useState<Rec[] | null>(null);
  const reconcile = useAct(() => api.post<Rec[]>("/submissions/reconcile-due"), {
    success: (r) => (r.length ? `${r.length} uncertain submission${r.length === 1 ? "" : "s"} checked with the receiving system.` : "No submission is waiting to be checked."),
    onDone: setChecked,
  });
  const list = ((policies.data?.policies ?? []) as Rec[]);
  const nameOf = (id: string | null) => String(list.find((p) => p.id === id)?.name ?? "a removed policy");
  return (
    <>
      <PageHeader
        title="Workflows"
        lead="What runs on its own: scheduled policies, their runs, follow-ups and checks on uncertain submissions. Every external action still follows your approval rules and today's limits."
        actions={<LinkButton href="/policies">Edit policies</LinkButton>}
      />

      <Section title="Right now" className="mt-0">
        <QueryState query={status} what="The automation status" lines={3}>
          {(d) => <AutomationStatus status={d} />}
        </QueryState>
      </Section>

      <Section title="Schedules" lead="A policy runs only while it is on. Turning one on or off, and what it may do, is under Policies.">
        <QueryState query={policies} what="Policies">
          {() => <Schedules policies={list} />}
        </QueryState>
      </Section>

      <Section title="Runs" lead="Newest first. A run that was interrupted resumes where it stopped and never repeats an external action.">
        <QueryState query={runs} what="Runs">
          {(rows) => (
            <DataTable
              testId="workflow-runs"
              rows={rows}
              rowKey={(r) => String(r.id)}
              caption="Policy runs"
              searchLabel="Search runs"
              emptyTitle="No run recorded"
              emptyHint={
                <>
                  A dry run from a policy&apos;s page shows what it would do without changing anything. <Link href="/policies">Open policies</Link>.
                </>
              }
              initialSort={{ key: "at", dir: "desc" }}
              pageSize={25}
              filters={<FilterSelect label="Policy" value={policy} onChange={setPolicy} testId="runs-policy" options={list.map((p) => ({ value: String(p.id), label: String(p.name) }))} />}
              columns={[
                { key: "at", header: "Started", value: (r) => r.started_at, cell: (r) => <span className="whitespace-nowrap">{fmtDateTime(r.started_at)}</span> },
                { key: "policy", header: "Policy", value: (r) => nameOf(r.policy_id), cell: (r) => (r.policy_id ? <Link href={`/policies/${r.policy_id}`}>{nameOf(r.policy_id)}</Link> : "None") },
                { key: "kind", header: "Kind", value: (r) => (r.dry_run ? "dry run" : r.trigger), cell: (r) => (r.dry_run ? "Dry run" : humanize(r.trigger ?? "run")) },
                { key: "status", header: "Result", value: (r) => r.status, cell: (r) => <Status value={r.status} /> },
                { key: "jobs", header: "Postings", value: (r) => r.jobs_done, align: "right", cell: (r) => <span className="num">{r.jobs_done} of {r.jobs_planned}</span> },
                { key: "note", header: "Outcome", value: (r) => outcomeSummary(r), cell: (r) => <span className={r.error ? "text-alert" : ""}>{outcomeSummary(r)}</span>, wide: true },
                { key: "engine", header: "Run by", value: (r) => r.engine, cell: (r) => ENGINE_TEXT[r.engine] ?? humanize(r.engine), wide: true },
                {
                  key: "open",
                  header: "Steps",
                  cell: (r) => (
                    <Button size="sm" onClick={() => setOpen(r)} data-testid="run-open">
                      Open
                    </Button>
                  ),
                },
              ]}
            />
          )}
        </QueryState>
      </Section>

      <FollowUps />

      <Section
        title="Uncertain submissions"
        lead="When a submission's result is unknown (a timeout, a dropped connection), nothing is sent again. The receiving system is asked what it has, and the attempt is settled from its answer."
        actions={
          <Button onClick={() => reconcile.mutate()} busy={reconcile.isPending} data-testid="reconcile-due">
            Check the ones that are due
          </Button>
        }
      >
        {checked === null ? (
          <p className="text-sm text-ink-2">Checks also run on their own. Each attempt and its checks are listed on the application&apos;s page.</p>
        ) : checked.length === 0 ? (
          <EmptyState title="Nothing was waiting to be checked" />
        ) : (
          <ul className="flex flex-col gap-2" data-testid="reconcile-results">
            {checked.map((c, i) => (
              <li key={String(c.attempt_id ?? c.id ?? i)} className="rounded-sm border border-rule bg-surface px-3 py-2 text-sm">
                <Status value={String(c.state ?? c.status ?? "checked")} />{" "}
                {c.application_id ? <Link href={`/applications/${c.application_id}`}>Open the application</Link> : null}
                {c.detail ? <span className="block text-xs text-ink-2">{String(c.detail)}</span> : null}
              </li>
            ))}
          </ul>
        )}
      </Section>

      <p className="mt-6 text-sm text-ink-2">
        The decision and evidence of every single step are under <Link href="/agents?tab=runs">Agents, Runs</Link>; who did what and when is under <Link href="/audit">Audit</Link>.
      </p>
      {open ? <RunDialog id={String(open.id)} policyName={nameOf(open.policy_id)} onClose={() => setOpen(null)} /> : null}
    </>
  );
}
