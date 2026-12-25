"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api/client";
import { problemText, useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog, Tabs } from "@/components/ui/dialog";
import { Badge, EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox } from "@/components/ui/form";
import { KeyValue, PageHeader, Section } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { PolicyEditor } from "@/features/policies/editor";
import { FlowCanvas } from "@/features/policies/flow";
import { actionText, scheduleText, toFlow, type Definition } from "@/features/policies/model";
import { RunResult, Simulation } from "@/features/policies/simulation";
import { fmtDateTime, humanize, shortHash, type Rec } from "@/lib/utils";

/** Enabling is a grant of permission: it shows what would be touched first and asks for an explicit acknowledgement when the policy would act on its own. */
function EnableDialog({ policy, onClose }: { policy: Rec; onClose: () => void }) {
  const path = { path: { policy_id: policy.id as string } };
  const [sim, setSim] = useState<Rec | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [ack, setAck] = useState(false);
  const auto = (policy.current?.automatic_external_actions ?? policy.automatic_external_actions ?? []) as string[];
  const simulate = useAct(() => api.post<Rec>("/policies/{policy_id}/simulate", undefined, path), {
    invalidate: false,
    onDone: setSim,
    onError: (e) => {
      setProblem(problemText(e));
      return true;
    },
  });
  useEffect(() => {
    simulate.mutate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const enable = useAct(() => api.post<Rec>("/policies/{policy_id}/enable", { acknowledge_external: ack }, path), {
    success: "Policy enabled.",
    onDone: onClose,
    onError: (e) => {
      if (e instanceof ApiError && e.code === "acknowledgement_required") {
        setProblem("This revision would act without asking you each time. Tick the acknowledgement to enable it.");
        return true;
      }
      setProblem(problemText(e));
      return true;
    },
  });
  return (
    <Dialog
      open
      wide
      onOpenChange={(o) => !o && onClose()}
      title={`Enable "${policy.name}"`}
      description={`Revision ${policy.current_revision_no} becomes active. This is what it would touch if it ran now.`}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Keep it off
          </Button>
          <Button variant={auto.length ? "danger" : "primary"} busy={enable.isPending} disabled={!sim || (auto.length > 0 && !ack)} onClick={() => enable.mutate()} data-testid="enable-confirm">
            Enable this policy
          </Button>
        </>
      }
    >
      {problem ? (
        <Notice tone="alert" title="Not enabled" className="mb-4">
          {problem}
        </Notice>
      ) : null}
      {sim ? <Simulation sim={sim} automatic={auto} /> : problem ? null : <p className="text-ink-2">Simulating against your current postings.</p>}
      {auto.length ? (
        <Checkbox
          className="mt-5 rounded-md border border-alert p-3"
          label={`I understand: once enabled, this policy will ${auto.map((a) => actionText(a).toLowerCase()).join(" and ")} without asking me each time, inside the daily limits.`}
          hint="You can switch the policy off, or use Stop automation, at any moment."
          checked={ack}
          onChange={(e) => setAck(e.target.checked)}
          data-testid="enable-acknowledge"
        />
      ) : null}
    </Dialog>
  );
}

function Versions({ policy }: { policy: Rec }) {
  const path = { path: { policy_id: policy.id as string } };
  const q = useGet<Rec[]>("/policies/{policy_id}/revisions", path);
  const [open, setOpen] = useState<number | null>(null);
  const detail = useGet<Rec>("/policies/{policy_id}/revisions/{revision_no}", { path: { policy_id: policy.id, revision_no: open ?? 0 } }, { enabled: open !== null });
  const rollback = useAct((n: number) => api.post("/policies/{policy_id}/rollback", { revision_no: n }, path), { success: (_r, n) => `Revision ${n} is current again, saved as a new revision.` });
  const shown = detail.data && open !== null ? toFlow(detail.data.definition as Definition) : null;
  return (
    <Section title="Versions" lead="Every save is a new revision. Rolling back copies an earlier revision forward as a new one, so history is never rewritten.">
      <QueryState query={q} what="Versions">
        {(rows) => (
          <DataTable
            testId="policy-revisions"
            rows={rows}
            rowKey={(r) => String(r.revision_no)}
            caption="Policy revisions"
            searchable={false}
            emptyTitle="No revision"
            initialSort={{ key: "no", dir: "desc" }}
            columns={[
              {
                key: "no",
                header: "Revision",
                value: (r) => r.revision_no,
                cell: (r) => (
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="num font-semibold">{r.revision_no}</span>
                    {r.is_active ? <Badge tone="terrain">Running</Badge> : null}
                    {r.is_current ? <Badge tone="airway">Latest</Badge> : null}
                  </span>
                ),
              },
              { key: "at", header: "Saved", value: (r) => r.created_at, cell: (r) => fmtDateTime(r.created_at) },
              { key: "by", header: "By", value: (r) => r.created_by, cell: (r) => (String(r.created_by).startsWith("system") ? "Built-in preset" : "You"), wide: true },
              { key: "what", header: "From", cell: (r) => r.source_text || ((r.notes ?? []) as string[]).join("; ") || "Edited in the visual editor", wide: true },
              { key: "digest", header: "Fingerprint", cell: (r) => <code className="text-xs">{shortHash(r.digest)}</code>, wide: true },
              {
                key: "x",
                header: "Actions",
                cell: (r) => (
                  <span className="flex flex-wrap gap-2">
                    <Button size="sm" onClick={() => setOpen(open === r.revision_no ? null : r.revision_no)} data-testid="revision-view">
                      {open === r.revision_no ? "Hide" : "View"}
                    </Button>
                    {r.is_current ? null : (
                      <ConfirmButton
                        label="Roll back to this"
                        confirmLabel={`Roll back to revision ${r.revision_no}`}
                        explain={policy.enabled ? "The policy is on: it starts running this definition immediately." : "This definition becomes the latest revision. The policy stays off."}
                        onConfirm={() => rollback.mutate(r.revision_no)}
                        busy={rollback.isPending}
                        testId="revision-rollback"
                      />
                    )}
                  </span>
                ),
              },
            ]}
          />
        )}
      </QueryState>
      {open !== null && shown ? (
        <div className="mt-4" data-testid="revision-detail">
          <h3 className="mb-2 text-base">Revision {open}</h3>
          <FlowCanvas nodes={shown.nodes} edges={shown.edges} label={`Revision ${open} of the policy`} />
        </div>
      ) : null}
    </Section>
  );
}

function History({ policy }: { policy: Rec }) {
  const q = useGet<Rec>("/policies/{policy_id}/history", { path: { policy_id: policy.id as string } });
  return (
    <QueryState query={q} what="History">
      {(h) => (
        <>
          <Section title="Runs">
            <DataTable
              testId="policy-runs"
              rows={(h.runs ?? []) as Rec[]}
              rowKey={(r) => r.id}
              caption="Runs of this policy"
              searchable={false}
              emptyTitle="This policy has not run"
              emptyHint="A dry run shows what it would do without changing anything."
              columns={[
                { key: "at", header: "Started", cell: (r) => fmtDateTime(r.started_at) },
                { key: "kind", header: "Kind", cell: (r) => (r.dry_run ? "Dry run" : humanize(r.trigger ?? "run")) },
                { key: "status", header: "Result", cell: (r) => <Status value={r.status} /> },
                { key: "rev", header: "Revision", align: "right", cell: (r) => <span className="num">{r.revision_no ?? ""}</span>, wide: true },
                { key: "jobs", header: "Postings", align: "right", cell: (r) => <span className="num">{r.jobs_done} of {r.jobs_planned}</span> },
                { key: "note", header: "Outcome", cell: (r) => r.error ?? (r.summary?.outcomes ? Object.entries(r.summary.outcomes as Rec).map(([k, v]) => `${v} ${humanize(k).toLowerCase()}`).join(", ") : ""), wide: true },
              ]}
            />
          </Section>
          <Section title="Changes">
            {((h.events ?? []) as Rec[]).length === 0 ? (
              <EmptyState title="No change recorded">Edits, enabling, disabling and rollbacks appear here.</EmptyState>
            ) : (
              <ol className="flex flex-col gap-2" data-testid="policy-events">
                {(h.events as Rec[]).map((e, i) => (
                  <li key={i} className="rounded-sm border border-rule bg-surface px-3 py-2 text-sm">
                    <span className="font-semibold">{humanize(String(e.action).replace(/^policy\./, ""))}</span> <span className="text-ink-2">{fmtDateTime(e.at)} by {String(e.actor).startsWith("user") ? "you" : String(e.actor).split(":")[0]}</span>
                    {e.detail && Object.keys(e.detail).length ? (
                      <span className="block text-xs break-words text-ink-2">
                        {Object.entries(e.detail as Rec)
                          .filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && v.length === 0))
                          .map(([k, v]) => `${humanize(k).toLowerCase()}: ${Array.isArray(v) ? v.join(", ") : typeof v === "object" ? JSON.stringify(v) : String(v).length > 20 && /^[0-9a-f]+$/.test(String(v)) ? shortHash(String(v)) : v}`)
                          .join("; ")}
                      </span>
                    ) : null}
                  </li>
                ))}
              </ol>
            )}
          </Section>
        </>
      )}
    </QueryState>
  );
}

export default function PolicyPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const path = { path: { policy_id: id } };
  const q = useGet<Rec>("/policies/{policy_id}", path);
  const schema = useGet<Rec>("/policies/schema", undefined, { staleTime: 600_000 });
  const [tab, setTab] = useState("flow");
  const [enabling, setEnabling] = useState(false);
  const [run, setRun] = useState<Rec | null>(null);
  const [sim, setSim] = useState<Rec | null>(null);
  const disable = useAct(() => api.post("/policies/{policy_id}/disable", undefined, path), { success: "Policy switched off. Its running work was cancelled." });
  const save = useAct((definition: Definition) => api.put<Rec>("/policies/{policy_id}", { definition }, path), {
    success: (p) => (p.enabled ? `Saved as revision ${p.current_revision_no}. The policy keeps running revision ${p.active_revision_no} until you activate the new one.` : `Saved as revision ${p.current_revision_no}.`),
  });
  const dry = useAct(() => api.post<Rec>("/policies/{policy_id}/dry-run", undefined, path), { success: "Dry run finished. Nothing was changed.", onDone: setRun });
  const real = useAct(() => api.post<Rec>("/policies/{policy_id}/run", undefined, path), { success: "Run finished.", onDone: setRun });
  const simulate = useAct(() => api.post<Rec>("/policies/{policy_id}/simulate", undefined, path), { invalidate: false, onDone: setSim });
  const remove = useAct(() => api.del("/policies/{policy_id}", path), { success: "Policy deleted.", onDone: () => router.push("/policies") });
  return (
    <QueryState query={q} what="This policy" lines={8}>
      {(p) => {
        const cur = (p.current ?? {}) as Rec;
        const auto = (cur.automatic_external_actions ?? p.automatic_external_actions ?? []) as string[];
        const def = cur.definition as Definition | undefined;
        return (
          <div data-testid="policy-detail">
            <p className="mb-2 text-sm">
              <Link href="/policies">Policies</Link>
            </p>
            <PageHeader
              title={p.name}
              lead={p.description || scheduleText(p.schedule)}
              actions={
                <>
                  <Badge tone={p.enabled ? "terrain" : "neutral"} className="px-2 py-1 text-sm">
                    {p.enabled ? `On, running revision ${p.active_revision_no}` : "Off"}
                  </Badge>
                  {p.enabled ? (
                    <>
                      {p.pending_activation ? (
                        <Button variant="primary" onClick={() => setEnabling(true)} data-testid="policy-activate">
                          Activate revision {p.current_revision_no}
                        </Button>
                      ) : null}
                      <Button onClick={() => disable.mutate()} busy={disable.isPending} data-testid="policy-disable">
                        Switch off
                      </Button>
                    </>
                  ) : (
                    <Button variant="primary" onClick={() => setEnabling(true)} data-testid="policy-enable">
                      Enable
                    </Button>
                  )}
                </>
              }
            />
            {p.pending_activation ? (
              <Notice tone="caution" title={`Revision ${p.current_revision_no} is saved but not running`} className="mb-5">
                The policy still runs revision {p.active_revision_no}. Review the simulation and activate the new revision when you are ready.
              </Notice>
            ) : null}
            {auto.length ? (
              <Notice tone="alert" title="The latest revision acts without asking you each time" className="mb-5">
                {auto.map(actionText).join(", ")}. Enabling it needs your explicit acknowledgement.
              </Notice>
            ) : null}
            <Tabs
              label="Policy sections"
              value={tab}
              onValueChange={setTab}
              tabs={[
                {
                  value: "flow",
                  label: "Flow and editor",
                  content:
                    def && schema.data ? (
                      <PolicyEditor key={String(cur.digest)} initial={def} schema={{ fields: schema.data.fields as string[], actions: schema.data.actions as string[] }} save={(d) => save.mutate(d)} saving={save.isPending} />
                    ) : (
                      <p className="text-ink-2">Loading the editor.</p>
                    ),
                },
                {
                  value: "simulation",
                  label: "Simulation and runs",
                  content: (
                    <>
                      <Section
                        title="What it would do now"
                        className="mt-0"
                        actions={
                          <>
                            <Button onClick={() => simulate.mutate()} busy={simulate.isPending} data-testid="policy-simulate">
                              Simulate again
                            </Button>
                            <Button onClick={() => dry.mutate()} busy={dry.isPending} data-testid="policy-dry-run">
                              Dry run
                            </Button>
                            <ConfirmButton label="Run now" confirmLabel="Run the policy now" explain={p.enabled ? "Runs the active revision once, inside today's limits. External actions follow the policy's approval rules." : "The policy is off. Enable it before a real run; a dry run works without."} onConfirm={() => real.mutate()} busy={real.isPending} disabled={!p.enabled} size="md" testId="policy-run" />
                          </>
                        }
                      >
                        {run ? (
                          <Notice tone={run.status === "completed" ? "terrain" : "caution"} title={run.dry_run ? "Dry run result" : "Run result"} className="mb-5">
                            <RunResult run={run} />
                          </Notice>
                        ) : null}
                        {(sim ?? cur.simulation) ? <Simulation sim={(sim ?? cur.simulation) as Rec} automatic={auto} /> : <EmptyState title="No simulation yet">Simulate to see what this policy would touch.</EmptyState>}
                      </Section>
                    </>
                  ),
                },
                { value: "versions", label: "Versions", count: p.current_revision_no ?? null, content: <Versions policy={p} /> },
                { value: "history", label: "History", content: <History policy={p} /> },
                {
                  value: "details",
                  label: "Details",
                  content: (
                    <Section title="Details" className="mt-0">
                      <KeyValue
                        columns={2}
                        items={[
                          ["Schedule", scheduleText(p.schedule)],
                          ["Next run", p.enabled ? fmtDateTime(p.next_run_at, "not scheduled") : "The policy is off"],
                          ["Last run", fmtDateTime(p.last_run_at, "never")],
                          ["E-mail", p.approvals?.email === "always" ? "Always asks you" : "May send without asking each time"],
                          ["Submission", p.approvals?.submission === "always" ? "Always asks you" : "May submit without asking each time"],
                          ["Daily limits", `${p.limits?.max_applications_per_day} applications, ${p.limits?.max_emails_per_day} e-mails`],
                          ["Latest revision", `${p.current_revision_no}, fingerprint ${shortHash(cur.digest)}`],
                          ["Origin", p.preset_key ? `Built-in preset (${p.preset_key})` : cur.source_text ? "Written in plain words" : "Visual editor"],
                        ]}
                      />
                      {cur.source_text ? (
                        <p className="mt-4 max-w-3xl text-sm">
                          <span className="font-semibold">Instruction as written:</span> {cur.source_text}
                        </p>
                      ) : null}
                      <div className="mt-6">
                        <ConfirmButton label="Delete this policy" confirmLabel="Delete policy" explain="The policy and its schedule are removed. Its past runs stay in the audit trail." onConfirm={() => remove.mutate()} busy={remove.isPending} variant="danger" size="md" testId="policy-delete" />
                      </div>
                    </Section>
                  ),
                },
              ]}
            />
            {enabling ? <EnableDialog policy={p} onClose={() => setEnabling(false)} /> : null}
          </div>
        );
      }}
    </QueryState>
  );
}
