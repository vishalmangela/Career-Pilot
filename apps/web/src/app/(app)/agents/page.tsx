"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Dialog, Tabs } from "@/components/ui/dialog";
import { Badge, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, FilterSelect, Input, Select } from "@/components/ui/form";
import { KeyValue, PageHeader } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDateTime, fmtMs, fmtNumber, humanize, type Rec } from "@/lib/utils";

const ENGINE_TEXT: Record<string, string> = { deterministic: "Rules only, no model", hybrid: "Rules, with optional model wording", model: "Model" };

function RunRows({ runs, showAgent }: { runs: Rec[]; showAgent: boolean }) {
  return (
    <DataTable
      testId="agent-runs"
      rows={runs}
      rowKey={(r) => r.id}
      caption="Recent runs"
      searchLabel="Search runs"
      emptyTitle="No run recorded"
      emptyHint="Runs appear here as you use the product."
      initialSort={{ key: "at", dir: "desc" }}
      columns={[
        ...(showAgent ? [{ key: "agent", header: "Capability", value: (r: Rec) => r.agent_key, cell: (r: Rec) => <span className="font-semibold">{humanize(r.agent_key)}</span> }] : []),
        { key: "at", header: "When", value: (r) => r.created_at, cell: (r) => fmtDateTime(r.created_at) },
        { key: "status", header: "Result", value: (r) => r.status, cell: (r) => <Status value={r.status} /> },
        { key: "engine", header: "Done by", value: (r) => r.provider_name ?? r.engine, cell: (r) => r.provider_name ?? ENGINE_TEXT[r.engine] ?? humanize(r.engine), wide: true },
        {
          key: "decision",
          header: "What it decided, and why",
          value: (r) => r.decision ?? r.error,
          cell: (r) => (
            <span className="break-words">
              {r.error ? <span className="text-alert">{r.error}</span> : (r.decision ?? "No decision recorded")}
              {((r.evidence ?? []) as unknown[]).length ? <span className="block text-xs text-ink-2">Evidence: {(r.evidence as unknown[]).map((e) => (typeof e === "string" ? e : Object.entries(e as Rec).map(([k, v]) => `${humanize(k).toLowerCase()} ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(", "))).join("; ")}</span> : null}
            </span>
          ),
        },
        { key: "ms", header: "Time", value: (r) => r.latency_ms, align: "right", cell: (r) => <span className="num">{fmtMs(r.latency_ms)}</span>, wide: true },
        { key: "cost", header: "Cost", value: (r) => r.cost, align: "right", cell: (r) => <span className="num">{r.cost ? fmtNumber(r.cost, 4) : "0"}</span>, wide: true },
        { key: "ref", header: "Reference", value: (r) => r.correlation_id, cell: (r) => <code className="text-xs">{String(r.correlation_id ?? "").slice(0, 12)}</code>, wide: true },
      ]}
    />
  );
}

function AgentDialog({ agent, providers, onClose }: { agent: Rec; providers: Rec[]; onClose: () => void }) {
  const runs = useGet<Rec[]>("/agents/{agent_key}/runs", { path: { agent_key: agent.key }, query: { limit: 20 } });
  const [f, setF] = useState({
    enabled: Boolean(agent.enabled), route: String(agent.route), provider_id: String(agent.provider_id ?? ""), use_model: Boolean(agent.use_model),
    budget_per_run: String(agent.budget_per_run ?? ""), budget_daily: String(agent.budget_daily ?? ""), timeout_s: String(agent.timeout_s ?? ""), retries: String(agent.retries ?? 0),
    permitted_tools: (agent.permitted_tools ?? []) as string[],
  });
  const num = (v: string) => (v.trim() === "" ? null : Number(v));
  const save = useAct(
    () =>
      api.patch("/agents/{agent_key}", { enabled: f.enabled, route: f.route, provider_id: f.provider_id || null, use_model: f.use_model, budget_per_run: num(f.budget_per_run), budget_daily: num(f.budget_daily), timeout_s: num(f.timeout_s), retries: Number(f.retries) || 0, permitted_tools: f.permitted_tools }, { path: { agent_key: agent.key } }),
    { success: "Capability saved.", onDone: onClose },
  );
  const tools = (agent.tools ?? []) as string[];
  return (
    <Dialog
      open
      wide
      onOpenChange={(o) => !o && onClose()}
      title={agent.name}
      description={agent.description}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} onClick={() => save.mutate()} data-testid="agent-save">
            Save capability
          </Button>
        </>
      }
    >
      <KeyValue
        columns={2}
        items={[
          ["Takes", Object.entries((agent.inputs ?? {}) as Rec).map(([k, v]) => `${humanize(k).toLowerCase()} (${v})`).join(", ") || "Nothing"],
          ["Produces", Object.entries((agent.outputs ?? {}) as Rec).map(([k, v]) => `${humanize(k).toLowerCase()} (${v})`).join(", ") || "Nothing"],
          ["How it works", ENGINE_TEXT[agent.engine] ?? humanize(agent.engine)],
          ["Handles sensitive data", agent.sensitive ? "Yes. Only providers approved for it are used." : "No"],
        ]}
      />
      <div className="mt-4 grid gap-4 border-t border-rule pt-4 sm:grid-cols-2">
        <Checkbox label="Enabled" hint="A disabled capability refuses to run and says so." checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} data-testid="agent-enabled" />
        <Checkbox label="May use a model" hint={agent.engine === "deterministic" ? "This capability works by rules only; the setting has no effect." : "Off: results are composed by rules only."} checked={f.use_model} onChange={(e) => setF({ ...f, use_model: e.target.checked })} />
        <Field label="Choose providers by">
          {(p) => (
            <Select {...p} value={f.route} onChange={(e) => setF({ ...f, route: e.target.value })}>
              {["cost", "quality", "latency", "privacy"].map((r) => (
                <option key={r} value={r}>
                  {humanize(r)}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Always use this provider" optional>
          {(p) => (
            <Select {...p} value={f.provider_id} onChange={(e) => setF({ ...f, provider_id: e.target.value })}>
              <option value="">No fixed provider</option>
              {providers.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.name}
                  {x.usable ? "" : " (not usable now)"}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Budget for one run" optional>{(p) => <Input {...p} inputMode="decimal" value={f.budget_per_run} onChange={(e) => setF({ ...f, budget_per_run: e.target.value })} />}</Field>
        <Field label="Budget for one day" optional>{(p) => <Input {...p} inputMode="decimal" value={f.budget_daily} onChange={(e) => setF({ ...f, budget_daily: e.target.value })} />}</Field>
        <Field label="Time limit, seconds">{(p) => <Input {...p} inputMode="decimal" value={f.timeout_s} onChange={(e) => setF({ ...f, timeout_s: e.target.value })} />}</Field>
        <Field label="Retries">{(p) => <Input {...p} inputMode="numeric" value={f.retries} onChange={(e) => setF({ ...f, retries: e.target.value })} />}</Field>
      </div>
      {tools.length ? (
        <fieldset className="mt-4 border-t border-rule pt-4">
          <legend className="text-sm font-semibold">Tools it may use</legend>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            {tools.map((t) => (
              <Checkbox key={t} label={<code className="text-sm">{t}</code>} checked={f.permitted_tools.includes(t)} onChange={(e) => setF({ ...f, permitted_tools: e.target.checked ? [...f.permitted_tools, t] : f.permitted_tools.filter((x) => x !== t) })} />
            ))}
          </div>
        </fieldset>
      ) : null}
      <h3 className="mt-5 mb-2 text-base">Its recent runs</h3>
      <QueryState query={runs} what="Runs">
        {(rows) => <RunRows runs={rows} showAgent={false} />}
      </QueryState>
    </Dialog>
  );
}

export default function AgentsPage() {
  const [tab, setTab] = useState("capabilities");
  const [group, setGroup] = useState("");
  const [editing, setEditing] = useState<Rec | null>(null);
  const agents = useGet<Rec[]>("/agents");
  const providers = useGet<Rec[]>("/providers");
  const runs = useGet<Rec[]>("/agent-runs", { query: { limit: 100 } }, { enabled: tab === "runs" });
  const toggle = useAct((a: Rec) => api.patch("/agents/{agent_key}", { enabled: !a.enabled }, { path: { agent_key: a.key } }), { success: (_r, a) => `${a.name} ${a.enabled ? "disabled" : "enabled"}.` });
  const groups = [...new Set((agents.data ?? []).map((a) => a.group as string))];
  return (
    <>
      <PageHeader title="Agents" lead="The capabilities that do the work, what each may use, and a record of every run with its decision and evidence." />
      <Tabs
        label="Agents"
        value={tab}
        onValueChange={setTab}
        tabs={[
          {
            value: "capabilities",
            label: "Capabilities",
            count: agents.data?.length ?? null,
            content: (
              <QueryState query={agents} what="Capabilities">
                {(rows) => (
                  <DataTable
                    testId="agents"
                    rows={rows.filter((a) => !group || a.group === group)}
                    rowKey={(r) => r.key}
                    caption="Capabilities"
                    searchLabel="Search capabilities"
                    emptyTitle="No capability"
                    filters={<FilterSelect label="Area" value={group} onChange={setGroup} testId="agents-group" options={groups.map((g) => ({ value: g, label: humanize(g) }))} />}
                    columns={[
                      {
                        key: "name",
                        header: "Capability",
                        value: (r) => `${r.name} ${r.description}`,
                        cell: (r) => (
                          <>
                            <span className="font-semibold">{r.name}</span>
                            <span className="block text-xs text-ink-2">{r.description}</span>
                          </>
                        ),
                      },
                      { key: "group", header: "Area", value: (r) => r.group, cell: (r) => humanize(r.group), wide: true },
                      { key: "engine", header: "How it works", value: (r) => r.engine, cell: (r) => (r.engine === "deterministic" ? "Rules only" : r.use_model ? "Rules, model wording allowed" : "Rules, model wording off"), wide: true },
                      { key: "route", header: "Providers by", value: (r) => r.route, cell: (r) => humanize(r.route), wide: true },
                      { key: "status", header: "Status", value: (r) => r.status, cell: (r) => (r.enabled ? <Status value={r.status} /> : <Badge tone="caution">Disabled</Badge>) },
                      {
                        key: "actions",
                        header: "Actions",
                        cell: (r) => (
                          <span className="flex flex-wrap gap-2">
                            <Button size="sm" onClick={() => setEditing(r)} data-testid="agent-open">
                              Settings and runs
                            </Button>
                            <Button size="sm" onClick={() => toggle.mutate(r)} busy={toggle.isPending && toggle.variables?.key === r.key} data-testid="agent-toggle">
                              {r.enabled ? "Disable" : "Enable"}
                            </Button>
                          </span>
                        ),
                      },
                    ]}
                  />
                )}
              </QueryState>
            ),
          },
          {
            value: "runs",
            label: "Run history",
            content: (
              <QueryState query={runs} what="Run history">
                {(rows) => <RunRows runs={rows} showAgent />}
              </QueryState>
            ),
          },
        ]}
      />
      {editing ? <AgentDialog agent={editing} providers={providers.data ?? []} onClose={() => setEditing(null)} /> : null}
    </>
  );
}
