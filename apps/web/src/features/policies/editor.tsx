"use client";

import { useMemo, useState } from "react";
import { api } from "@/lib/api/client";
import { problemText, useAct } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select, Textarea } from "@/components/ui/form";
import { Panel } from "@/components/ui/layout";
import { humanize, splitList, type Rec } from "@/lib/utils";
import { FlowCanvas } from "./flow";
import { DAYS, OPS, actionText, automaticExternal, blankBranch, isExternal, parseValue, toFlow, valueText, type Branch, type Definition } from "./model";
import { Simulation } from "./simulation";

type Schema = { fields: string[]; actions: string[] };

function Lines({ label, hint, value, onChange, testId }: { label: string; hint?: string; value: string[]; onChange: (v: string[]) => void; testId?: string }) {
  return (
    <Field label={label} hint={hint ?? "One on each line, or separated by commas."}>
      {(p) => <Textarea {...p} rows={2} defaultValue={value.join("\n")} key={value.join("|")} onBlur={(e) => onChange(splitList(e.target.value))} data-testid={testId} />}
    </Field>
  );
}

function TriggerForm({ def, set }: { def: Definition; set: (d: Definition) => void }) {
  const s = def.trigger.schedule ?? { kind: "interval" as const, every_hours: 4, at: null, days: [...DAYS], timezone: Intl.DateTimeFormat().resolvedOptions().timeZone };
  const put = (patch: Partial<typeof s>) => set({ ...def, trigger: { type: "schedule", schedule: { ...s, ...patch } } });
  return (
    <div className="flex flex-col gap-4">
      <Field label="Run">
        {(p) => (
          <Select {...p} value={s.kind} onChange={(e) => put(e.target.value === "daily" ? { kind: "daily", at: s.at ?? "08:00", every_hours: null } : { kind: "interval", every_hours: s.every_hours ?? 4, at: null })} data-testid="trigger-kind">
            <option value="interval">Every few hours</option>
            <option value="daily">Once a day at a set time</option>
          </Select>
        )}
      </Field>
      {s.kind === "daily" ? (
        <Field label="At">{(p) => <Input {...p} type="time" value={s.at ?? ""} onChange={(e) => put({ at: e.target.value })} data-testid="trigger-at" />}</Field>
      ) : (
        <Field label="Every, hours" hint="1 to 24.">{(p) => <Input {...p} inputMode="numeric" value={String(s.every_hours ?? "")} onChange={(e) => put({ every_hours: Number(e.target.value) || null })} data-testid="trigger-hours" />}</Field>
      )}
      <fieldset>
        <legend className="text-sm font-semibold">On these days</legend>
        <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
          {DAYS.map((d) => (
            <Checkbox key={d} label={humanize(d)} checked={s.days.includes(d)} onChange={(e) => put({ days: DAYS.filter((x) => (x === d ? e.target.checked : s.days.includes(x))) })} />
          ))}
        </div>
      </fieldset>
      <Field label="Time zone">{(p) => <Input {...p} value={s.timezone} onChange={(e) => put({ timezone: e.target.value })} />}</Field>
    </div>
  );
}

function SearchForm({ def, set }: { def: Definition; set: (d: Definition) => void }) {
  const s = def.search;
  const put = (patch: Partial<typeof s>) => set({ ...def, search: { ...s, ...patch } });
  return (
    <div className="flex flex-col gap-4">
      <Lines label="Roles" hint="Leave empty for any role. One on each line." value={s.roles} onChange={(roles) => put({ roles })} testId="search-roles" />
      <Lines label="Locations" hint="Leave empty for any location." value={s.locations} onChange={(locations) => put({ locations })} />
      <Lines label="Remote in these countries" value={s.remote_countries} onChange={(remote_countries) => put({ remote_countries })} />
      <Field label="Posted in the last, days" hint="1 to 365. Empty means any age.">
        {(p) => <Input {...p} inputMode="numeric" value={String(s.max_posting_age_days ?? "")} onChange={(e) => put({ max_posting_age_days: e.target.value.trim() ? Number(e.target.value) || null : null })} data-testid="search-age" />}
      </Field>
      <Lines label="Never these employers" value={s.exclude_employers} onChange={(exclude_employers) => put({ exclude_employers })} />
      <Checkbox label="Skip postings I already applied to" checked={s.exclude_prior_applications} onChange={(e) => put({ exclude_prior_applications: e.target.checked })} />
    </div>
  );
}

function BranchForm({ def, set, index, schema, onRemoved }: { def: Definition; set: (d: Definition) => void; index: number; schema: Schema; onRemoved: () => void }) {
  const b = def.branches[index];
  const [adding, setAdding] = useState(schema.actions[0] ?? "shortlist");
  if (!b) return null;
  const put = (patch: Partial<Branch>) => set({ ...def, branches: def.branches.map((x, i) => (i === index ? { ...x, ...patch } : x)) });
  const move = (j: number, by: number) => {
    const actions = [...b.actions];
    const [a] = actions.splice(j, 1);
    actions.splice(j + by, 0, a);
    put({ actions });
  };
  return (
    <div className="flex flex-col gap-4">
      <Field label="Name">{(p) => <Input {...p} value={b.name} onChange={(e) => put({ name: e.target.value })} data-testid="branch-name" />}</Field>
      <fieldset>
        <legend className="text-sm font-semibold">Applies when all of these are true</legend>
        <ul className="mt-2 flex flex-col gap-2">
          {b.when.map((c, j) => (
            <li key={j} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-2 rounded-sm border border-rule p-2">
              <Select aria-label={`Condition ${j + 1}: what`} value={c.field} onChange={(e) => put({ when: b.when.map((x, k) => (k === j ? { ...x, field: e.target.value } : x)) })}>
                {[...new Set([...schema.fields, c.field])].map((f) => (
                  <option key={f} value={f}>
                    {humanize(f)}
                  </option>
                ))}
              </Select>
              <Select aria-label={`Condition ${j + 1}: comparison`} value={c.op} onChange={(e) => put({ when: b.when.map((x, k) => (k === j ? { ...x, op: e.target.value, value: parseValue(e.target.value, valueText(x.value)) } : x)) })}>
                {OPS.map((o) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </Select>
              <Input aria-label={`Condition ${j + 1}: value`} value={valueText(c.value)} onChange={(e) => put({ when: b.when.map((x, k) => (k === j ? { ...x, value: parseValue(x.op, e.target.value) } : x)) })} data-testid="condition-value" />
              <Button size="sm" variant="ghost" onClick={() => put({ when: b.when.filter((_, k) => k !== j) })}>
                Remove condition
              </Button>
            </li>
          ))}
        </ul>
        <Button size="sm" className="mt-2" onClick={() => put({ when: [...b.when, { field: schema.fields.includes("score") ? "score" : (schema.fields[0] ?? "score"), op: ">=", value: 80 }] })} data-testid="condition-add">
          Add a condition
        </Button>
      </fieldset>
      <fieldset>
        <legend className="text-sm font-semibold">Then, in this order</legend>
        <ol className="mt-2 flex flex-col gap-2">
          {b.actions.map((a, j) => (
            <li key={j} className="flex flex-wrap items-center gap-2 rounded-sm border border-rule p-2 text-sm" style={isExternal(a.type) ? { borderColor: "var(--clearance)" } : undefined}>
              <span className="min-w-0 flex-1 font-semibold">
                {j + 1}. {actionText(a.type)}
              </span>
              <Button size="sm" variant="ghost" disabled={j === 0} onClick={() => move(j, -1)} aria-label={`Move ${actionText(a.type)} earlier`}>
                Earlier
              </Button>
              <Button size="sm" variant="ghost" disabled={j === b.actions.length - 1} onClick={() => move(j, 1)} aria-label={`Move ${actionText(a.type)} later`}>
                Later
              </Button>
              <Button size="sm" variant="ghost" onClick={() => put({ actions: b.actions.filter((_, k) => k !== j) })} aria-label={`Remove ${actionText(a.type)}`}>
                Remove
              </Button>
            </li>
          ))}
        </ol>
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <Field label="Add a step" className="min-w-48 flex-1">
            {(p) => (
              <Select {...p} value={adding} onChange={(e) => setAdding(e.target.value)} data-testid="action-add-type">
                {schema.actions.map((t) => (
                  <option key={t} value={t}>
                    {actionText(t)}
                    {isExternal(t) ? " (external)" : ""}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Button onClick={() => put({ actions: [...b.actions, { type: adding, params: {} }] })} data-testid="action-add">
            Add step
          </Button>
        </div>
      </fieldset>
      <Checkbox label="Stop here when this branch applies" hint="Off: later branches are also checked for the same posting." checked={b.stop} onChange={(e) => put({ stop: e.target.checked })} />
      <div>
        <Button
          variant="danger"
          size="sm"
          onClick={() => {
            set({ ...def, branches: def.branches.filter((_, i) => i !== index) });
            onRemoved();
          }}
          data-testid="branch-remove"
        >
          Remove this branch
        </Button>
      </div>
    </div>
  );
}

function Guardrails({ def, set }: { def: Definition; set: (d: Definition) => void }) {
  const l = def.limits;
  const lim = (k: keyof typeof l) => (e: React.ChangeEvent<HTMLInputElement>) => set({ ...def, limits: { ...l, [k]: k === "budget_per_run" ? (e.target.value.trim() ? Number(e.target.value) : null) : Number(e.target.value) || 0 } });
  return (
    <Panel>
      <h3 className="text-base">Approvals and limits</h3>
      <div className="mt-3 grid gap-4 sm:grid-cols-2">
        <Field label="Sending e-mail" hint="Permission for e-mail is separate from permission to submit.">
          {(p) => (
            <Select {...p} value={def.approvals.email} onChange={(e) => set({ ...def, approvals: { ...def.approvals, email: e.target.value as "always" | "policy" } })} data-testid="approval-email">
              <option value="always">Always ask me for each e-mail</option>
              <option value="policy">This policy may send without asking each time</option>
            </Select>
          )}
        </Field>
        <Field label="Submitting applications">
          {(p) => (
            <Select {...p} value={def.approvals.submission} onChange={(e) => set({ ...def, approvals: { ...def.approvals, submission: e.target.value as "always" | "policy" } })} data-testid="approval-submission">
              <option value="always">Always ask me for each submission</option>
              <option value="policy">This policy may submit without asking each time</option>
            </Select>
          )}
        </Field>
      </div>
      <div className="mt-4 grid gap-4 sm:grid-cols-3">
        <Field label="Applications a day, at most">{(p) => <Input {...p} inputMode="numeric" value={String(l.max_applications_per_day)} onChange={lim("max_applications_per_day")} data-testid="limit-applications" />}</Field>
        <Field label="E-mails a day, at most">{(p) => <Input {...p} inputMode="numeric" value={String(l.max_emails_per_day)} onChange={lim("max_emails_per_day")} />}</Field>
        <Field label="Postings in one run, at most">{(p) => <Input {...p} inputMode="numeric" value={String(l.max_jobs_per_run)} onChange={lim("max_jobs_per_run")} />}</Field>
        <Field label="Follow-ups, at most" hint="0 to 5.">{(p) => <Input {...p} inputMode="numeric" value={String(l.max_followups)} onChange={lim("max_followups")} />}</Field>
        <Field label="Retries, at most">{(p) => <Input {...p} inputMode="numeric" value={String(l.max_retries)} onChange={lim("max_retries")} />}</Field>
        <Field label="Budget for one run" optional>{(p) => <Input {...p} inputMode="decimal" value={l.budget_per_run === null ? "" : String(l.budget_per_run)} onChange={lim("budget_per_run")} />}</Field>
      </div>
    </Panel>
  );
}

/**
 * Visual editor. Pick a step on the canvas to edit it. "Check and simulate" sends the definition to the
 * server, which normalises it and reports the records and external actions it would affect; only a
 * definition checked that way can be saved, and saving never changes what an enabled policy runs.
 */
export function PolicyEditor({ initial, schema, save, saving, saveLabel = "Save as a new revision" }: { initial: Definition; schema: Schema; save: (definition: Definition) => void; saving: boolean; saveLabel?: string }) {
  const [def, setDef] = useState<Definition>(initial);
  const [selected, setSelected] = useState<string | null>("trigger");
  const [checked, setChecked] = useState<{ key: string; result: Rec } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const key = JSON.stringify(def);
  const flow = useMemo(() => toFlow(def), [def]);
  const node = flow.nodes.find((n) => n.id === selected) ?? null;
  const changed = key !== JSON.stringify(initial);
  const current = checked?.key === key ? checked.result : null;
  const check = useAct(() => api.post<Rec>("/policies/validate", { definition: def }), {
    invalidate: false,
    onDone: (r) => {
      setProblem(null);
      // the server's normalised form becomes the working copy, so what is saved is exactly what was simulated
      const normal = r.definition as Definition;
      setDef(normal);
      setChecked({ key: JSON.stringify(normal), result: r });
    },
    onError: (e) => {
      setProblem(problemText(e));
      return true;
    },
  });
  const auto = automaticExternal(def);
  return (
    <div className="flex flex-col gap-5" data-testid="policy-editor">
      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_24rem]">
        <div className="min-w-0">
          <FlowCanvas nodes={flow.nodes} edges={flow.edges} selected={selected} onSelect={setSelected} label="Policy steps. Choose a step to edit it." />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <Button
              onClick={() => {
                setDef({ ...def, branches: [...def.branches, blankBranch(def.branches.length + 1)] });
                setSelected(`branch-${def.branches.length}`);
              }}
              data-testid="branch-add"
            >
              Add a branch
            </Button>
            <span className="text-sm text-ink-2">Steps in magenta reach outside the product.</span>
          </div>
        </div>
        <Panel aria-live="polite" data-testid="step-form">
          <h3 className="text-base">{node ? (node.kind === "trigger" ? "When it runs" : node.kind === "search" ? "Which postings it looks at" : `Branch: ${def.branches[node.branch ?? 0]?.name ?? ""}`) : "Choose a step"}</h3>
          <div className="mt-3">
            {!node ? (
              <p className="text-sm text-ink-2">Choose a step on the canvas to edit it.</p>
            ) : node.kind === "trigger" ? (
              <TriggerForm def={def} set={setDef} />
            ) : node.kind === "search" ? (
              <SearchForm def={def} set={setDef} />
            ) : (
              <BranchForm def={def} set={setDef} index={node.branch ?? 0} schema={schema} onRemoved={() => setSelected("search")} />
            )}
          </div>
        </Panel>
      </div>

      <Field label="Name" className="max-w-xl">{(p) => <Input {...p} value={def.name} onChange={(e) => setDef({ ...def, name: e.target.value })} maxLength={200} data-testid="policy-name" />}</Field>
      <Guardrails def={def} set={setDef} />

      {auto.length ? (
        <Notice tone="alert" title="As edited, this policy would act without asking you each time">
          {auto.map(actionText).join(", ")}. Check and simulate to see exactly which records and recipients. Enabling it will need your explicit acknowledgement.
        </Notice>
      ) : null}
      {problem ? (
        <Notice tone="alert" title="This definition is not valid yet">
          <span data-testid="editor-problem">{problem}</span>
        </Notice>
      ) : null}

      <div className="flex flex-wrap items-center gap-3">
        <Button variant="primary" onClick={() => check.mutate()} busy={check.isPending} data-testid="policy-check">
          Check and simulate
        </Button>
        <Button onClick={() => save(def)} busy={saving} disabled={!current || !changed} data-testid="policy-save">
          {saveLabel}
        </Button>
        <Button
          variant="ghost"
          disabled={!changed}
          onClick={() => {
            setDef(initial);
            setChecked(null);
            setProblem(null);
          }}
        >
          Discard changes
        </Button>
        <span className="text-sm text-ink-2" data-testid="editor-state">
          {!changed ? "No changes." : current ? "Checked. Review the simulation below, then save." : "Changed since the last check. Check and simulate before saving."}
        </span>
      </div>

      {current ? (
        <Panel>
          <h3 className="mb-3 text-base">Simulation of the edited policy</h3>
          <Simulation sim={current.simulation as Rec} automatic={(current.automatic_external_actions ?? []) as string[]} />
        </Panel>
      ) : null}
    </div>
  );
}
