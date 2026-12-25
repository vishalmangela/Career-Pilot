"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { problemText, useAct, useGet } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Badge, EmptyState, Notice, QueryState } from "@/components/ui/feedback";
import { Field, Input, Textarea } from "@/components/ui/form";
import { PageHeader, Panel, Section, Strip } from "@/components/ui/layout";
import { FlowCanvas } from "@/features/policies/flow";
import { actionText, scheduleText, toFlow, type Definition, type Schedule } from "@/features/policies/model";
import { Simulation } from "@/features/policies/simulation";
import { AutomationStatus } from "@/features/policies/status";
import { fmtDateTime, relTime, type Rec } from "@/lib/utils";

function Compose() {
  const router = useRouter();
  const schema = useGet<Rec>("/policies/schema", undefined, { staleTime: 600_000 });
  const [text, setText] = useState("");
  const [name, setName] = useState("");
  const [compiled, setCompiled] = useState<{ text: string; result: Rec } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const compile = useAct(() => api.post<Rec>("/policies/compile", { instruction: text, timezone }), {
    invalidate: false,
    onDone: (r) => {
      setProblem(null);
      setCompiled({ text, result: r });
      setName(String((r.definition as Definition).name ?? ""));
    },
    onError: (e) => {
      setProblem(problemText(e));
      return true;
    },
  });
  const save = useAct(() => api.post<Rec>("/policies", { instruction: text, timezone, name: name || null }), {
    success: "Policy saved. It is off until you enable it.",
    onDone: (p) => router.push(`/policies/${p.id}`),
  });
  const fresh = compiled && compiled.text === text ? compiled.result : null;
  const def = fresh ? (fresh.definition as Definition) : null;
  const flow = def ? toFlow(def) : null;
  return (
    <Section title="Write a policy in plain words" lead="Describe when to look, what to look for and what to prepare. You see exactly what it turns into, and what it would touch, before anything is saved. A new policy is always off until you enable it.">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          compile.mutate();
        }}
        className="flex max-w-4xl flex-col gap-3"
        data-testid="compile-form"
      >
        <Field label="Instruction" hint={schema.data ? `For example: ${schema.data.example_instruction}` : undefined}>
          {(p) => <Textarea {...p} rows={4} value={text} maxLength={2000} onChange={(e) => setText(e.target.value)} data-testid="compile-text" />}
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" busy={compile.isPending} disabled={!text.trim()} data-testid="compile-run">
            Turn into a policy and simulate
          </Button>
          {schema.data ? (
            <Button variant="ghost" onClick={() => setText(String(schema.data?.example_instruction ?? ""))} data-testid="compile-example">
              Use the example
            </Button>
          ) : null}
        </div>
      </form>
      {problem ? (
        <Notice tone="alert" title="That instruction could not be turned into a policy" className="mt-4 max-w-4xl">
          {problem}
        </Notice>
      ) : null}
      {compiled && !fresh ? <p className="mt-3 text-sm text-caution">The instruction changed since the preview below was made. Run it again to refresh.</p> : null}
      {fresh && def && flow ? (
        <div className="mt-5 flex flex-col gap-5" data-testid="compile-preview">
          {((fresh.notes ?? []) as string[]).length ? (
            <Notice tone="caution" title="How the instruction was read">
              <ul className="list-disc pl-5">
                {(fresh.notes as string[]).map((n, i) => (
                  <li key={i}>{n}</li>
                ))}
              </ul>
            </Notice>
          ) : null}
          <p className="text-sm">
            <span className="font-semibold">Runs:</span> {scheduleText(def.trigger.schedule)}. <span className="font-semibold">Approvals:</span> e-mail {def.approvals.email === "always" ? "always asks you" : "may go without asking"}, submission {def.approvals.submission === "always" ? "always asks you" : "may go without asking"}.
          </p>
          <FlowCanvas nodes={flow.nodes} edges={flow.edges} label="The policy this instruction turns into" />
          <Panel>
            <h3 className="mb-3 text-base">What it would affect right now</h3>
            <Simulation sim={fresh.simulation as Rec} automatic={(fresh.automatic_external_actions ?? []) as string[]} />
          </Panel>
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Name" className="min-w-64 flex-1">{(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} data-testid="compile-name" />}</Field>
            <Button variant="primary" onClick={() => save.mutate()} busy={save.isPending} data-testid="compile-save">
              Save this policy, switched off
            </Button>
          </div>
        </div>
      ) : null}
    </Section>
  );
}

export default function PoliciesPage() {
  const q = useGet<Rec>("/policies");
  return (
    <>
      <PageHeader title="Policies" lead="Standing instructions for what may be prepared, and what may be sent or submitted, on your behalf. Default: everything external waits for your approval." actions={<LinkButton href="/workflows">Runs and schedule</LinkButton>} />
      <QueryState query={q} what="Policies">
        {(d) => (
          <>
            <Section title="Today" className="mt-0">
              <AutomationStatus status={d.status as Rec} />
            </Section>
            <Section title="Your policies">
              {(d.policies as Rec[]).length === 0 ? (
                <EmptyState title="No policy yet">Write one below. Until then nothing runs on its own.</EmptyState>
              ) : (
                <ul className="flex flex-col gap-2" data-testid="policies-list">
                  {(d.policies as Rec[]).map((p) => {
                    const auto = (p.automatic_external_actions ?? []) as string[];
                    return (
                      <Strip as="li" key={p.id} tone={!p.enabled ? "neutral" : auto.length ? "clearance" : "terrain"} data-testid="policy-row">
                        <div className="flex flex-wrap items-start justify-between gap-3">
                          <div className="min-w-0">
                            <p className="flex flex-wrap items-center gap-2 font-semibold">
                              <Link href={`/policies/${p.id}`}>{p.name}</Link>
                              <Badge tone={p.enabled ? "terrain" : "neutral"}>{p.enabled ? "On" : "Off"}</Badge>
                              {p.pending_activation ? <Badge tone="caution">Newer revision not active yet</Badge> : null}
                              {auto.length ? <Badge tone="alert">Acts without asking: {auto.map((a) => actionText(a).toLowerCase()).join(", ")}</Badge> : <Badge tone="clearance">External actions wait for approval</Badge>}
                            </p>
                            {p.description ? <p className="text-sm break-words text-ink-2">{p.description}</p> : null}
                            <p className="mt-1 text-sm text-ink-2">
                              {scheduleText(p.schedule as Schedule | null)}. Revision {p.active_revision_no ?? p.current_revision_no}. Last run {p.last_run_at ? relTime(p.last_run_at) : "never"}
                              {p.enabled && p.next_run_at ? `, next ${fmtDateTime(p.next_run_at)}` : ""}.
                            </p>
                          </div>
                          <LinkButton href={`/policies/${p.id}`} size="sm" data-testid="policy-open">
                            Open
                          </LinkButton>
                        </div>
                      </Strip>
                    );
                  })}
                </ul>
              )}
            </Section>
          </>
        )}
      </QueryState>
      <Compose />
    </>
  );
}
