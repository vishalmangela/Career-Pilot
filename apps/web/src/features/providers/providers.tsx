"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, EmptyState, Evidence, Notice, QueryState } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select } from "@/components/ui/form";
import { KeyValue, Section, Strip } from "@/components/ui/layout";
import { QuickConnect } from "./quick-connect";
import { fmtDateTime, fmtMs, humanize, type Rec } from "@/lib/utils";

const PRIVACY_TEXT: Record<string, string> = { local: "Stays on this machine", private_cloud: "Private cloud you control", public_cloud: "Public cloud service" };
const REASON_TEXT: Record<string, string> = {
  disabled: "It is switched off",
  destination_not_approved: "Sending data there has not been approved",
  no_credential: "No credential is set",
  local_only: "The account is in local-only mode",
  blocked_by_mode: "Model calls are disabled on this installation",
  not_allowed_host: "Its address is not on the allowed list",
  no_generate: "It cannot generate text",
  timeout: "It did not answer in time",
};
export const reasonText = (r: string | null | undefined) => (r ? (REASON_TEXT[r] ?? humanize(r)) : "");

type Form = Record<string, string | boolean>;
const num = (v: string | boolean) => (typeof v === "string" && v.trim() !== "" ? Number(v) : null);
const str = (v: string | boolean) => (typeof v === "string" && v.trim() !== "" ? v.trim() : null);

function ProviderDialog({ catalog, secrets, existing, onClose }: { catalog: Rec; secrets: Rec[]; existing: Rec | null; onClose: () => void }) {
  const kinds = (catalog.kinds ?? []) as Rec[];
  const from = (p: Rec | null, kind: Rec | undefined): Form => ({
    name: p?.name ?? "", kind: p?.kind ?? kind?.kind ?? "", endpoint: p?.endpoint ?? "", secret_ref_id: p?.secret_ref_id ?? "", auth_type: p?.auth_type ?? kind?.auth_types?.[0] ?? "bearer",
    region: p?.region ?? "", model: p?.model ?? kind?.default_model ?? "", embedding_model: p?.embedding_model ?? "", deployment: p?.deployment ?? "", api_version: p?.api_version ?? "",
    price_in_per_mtok: String(p?.price_in_per_mtok ?? ""), price_out_per_mtok: String(p?.price_out_per_mtok ?? ""), currency: p?.currency ?? "USD", budget_daily: String(p?.budget_daily ?? ""), budget_monthly: String(p?.budget_monthly ?? ""),
    privacy: p?.privacy ?? kind?.default_privacy ?? "public_cloud", priority: String(p?.priority ?? 100), quality_tier: String(p?.quality_tier ?? 2), latency_tier: String(p?.latency_tier ?? 2),
    timeout_s: String(p?.timeout_s ?? 60), max_output_tokens: String(p?.max_output_tokens ?? 1024), enabled: Boolean(p?.enabled ?? false),
  });
  const [f, setF] = useState<Form>(from(existing, kinds[0]));
  const kind = kinds.find((k) => k.kind === f.kind);
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setF({ ...f, [k]: e.target.value });
  const body = () => ({
    name: String(f.name).trim(), kind: f.kind, endpoint: str(f.endpoint), secret_ref_id: str(f.secret_ref_id), auth_type: f.auth_type, region: str(f.region), model: str(f.model), embedding_model: str(f.embedding_model),
    deployment: str(f.deployment), api_version: str(f.api_version), price_in_per_mtok: num(f.price_in_per_mtok), price_out_per_mtok: num(f.price_out_per_mtok), currency: String(f.currency).toUpperCase(),
    budget_daily: num(f.budget_daily), budget_monthly: num(f.budget_monthly), privacy: f.privacy, priority: num(f.priority) ?? 100, quality_tier: num(f.quality_tier) ?? 2, latency_tier: num(f.latency_tier) ?? 2,
    timeout_s: num(f.timeout_s) ?? 60, max_output_tokens: num(f.max_output_tokens) ?? 1024, enabled: f.enabled,
  });
  const save = useAct(
    () => {
      const b = body();
      if (!existing) return api.post("/providers", b);
      const { kind: _kind, ...patch } = b;
      return api.patch("/providers/{provider_id}", patch, { path: { provider_id: existing.id } });
    },
    { success: existing ? "Provider saved." : "Provider added. Test the connection before you rely on it.", onDone: onClose },
  );
  return (
    <Dialog
      open
      wide
      onOpenChange={(o) => !o && onClose()}
      title={existing ? `Edit ${existing.name}` : "Add a provider"}
      description="Credentials are never typed here. Pick a secret reference; add one under Settings."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} disabled={!String(f.name).trim() || !f.kind} onClick={() => save.mutate()} data-testid="provider-save">
            {existing ? "Save provider" : "Add provider"}
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Kind">
          {(p) => (
            <Select
              {...p}
              value={String(f.kind)}
              disabled={Boolean(existing)}
              onChange={(e) => {
                const k = kinds.find((x) => x.kind === e.target.value);
                setF({ ...f, kind: e.target.value, privacy: k?.default_privacy ?? f.privacy, auth_type: k?.auth_types?.[0] ?? "bearer", model: k?.default_model ?? "" });
              }}
              data-testid="provider-kind"
            >
              {kinds.map((k) => (
                <option key={k.kind} value={k.kind}>
                  {k.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Name">{(p) => <Input {...p} value={String(f.name)} onChange={set("name")} maxLength={80} data-testid="provider-name" />}</Field>
        {kind ? (
          <p className="text-sm text-ink-2 sm:col-span-2">
            {kind.setup ? `${kind.setup} ` : ""}Needs: {((kind.requires ?? []) as string[]).map((r) => humanize(r).toLowerCase()).join(", ") || "nothing"}. In this repository this kind is <Evidence label={kind.verification} live={kind.live_verified} />.{" "}
            {kind.docs ? (
              <a href={kind.docs} target="_blank" rel="noreferrer noopener">
                Provider documentation
              </a>
            ) : null}
          </p>
        ) : null}
        <Field label="Address" hint={kind?.default_endpoint ? `Empty uses ${kind.default_endpoint}` : undefined} optional className="sm:col-span-2">
          {(p) => <Input {...p} type="url" value={String(f.endpoint)} onChange={set("endpoint")} data-testid="provider-endpoint" />}
        </Field>
        <Field label="Credential" hint="A secret reference. The value is never shown." optional>
          {(p) => (
            <Select {...p} value={String(f.secret_ref_id)} onChange={set("secret_ref_id")} data-testid="provider-secret">
              <option value="">None</option>
              {secrets.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} ({s.backend})
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Sign in with">
          {(p) => (
            <Select {...p} value={String(f.auth_type)} onChange={set("auth_type")}>
              {[...new Set([...((kind?.auth_types ?? ["bearer"]) as string[]), String(f.auth_type)])].map((a) => (
                <option key={a} value={a}>
                  {humanize(a)}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Model" optional>{(p) => <Input {...p} value={String(f.model)} onChange={set("model")} data-testid="provider-model" />}</Field>
        <Field label="Embedding model" optional>{(p) => <Input {...p} value={String(f.embedding_model)} onChange={set("embedding_model")} />}</Field>
        <Field label="Region" optional>{(p) => <Input {...p} value={String(f.region)} onChange={set("region")} />}</Field>
        <Field label="Deployment" optional>{(p) => <Input {...p} value={String(f.deployment)} onChange={set("deployment")} />}</Field>
        <Field label="API version" optional>{(p) => <Input {...p} value={String(f.api_version)} onChange={set("api_version")} />}</Field>
        <Field label="Where the data goes">
          {(p) => (
            <Select {...p} value={String(f.privacy)} onChange={set("privacy")} data-testid="provider-privacy">
              {((catalog.privacy ?? []) as string[]).map((x) => (
                <option key={x} value={x}>
                  {PRIVACY_TEXT[x] ?? humanize(x)}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Price in, per million tokens" optional>{(p) => <Input {...p} inputMode="decimal" value={String(f.price_in_per_mtok)} onChange={set("price_in_per_mtok")} />}</Field>
        <Field label="Price out, per million tokens" optional>{(p) => <Input {...p} inputMode="decimal" value={String(f.price_out_per_mtok)} onChange={set("price_out_per_mtok")} />}</Field>
        <Field label="Currency">{(p) => <Input {...p} value={String(f.currency)} onChange={set("currency")} maxLength={3} />}</Field>
        <Field label="Budget for one day" optional>{(p) => <Input {...p} inputMode="decimal" value={String(f.budget_daily)} onChange={set("budget_daily")} data-testid="provider-budget-daily" />}</Field>
        <Field label="Budget for one month" optional>{(p) => <Input {...p} inputMode="decimal" value={String(f.budget_monthly)} onChange={set("budget_monthly")} />}</Field>
        <Field label="Order" hint="Lower is tried first when two are otherwise equal.">{(p) => <Input {...p} inputMode="numeric" value={String(f.priority)} onChange={set("priority")} />}</Field>
        <Field label="Quality tier" hint="1 is highest.">{(p) => <Input {...p} inputMode="numeric" value={String(f.quality_tier)} onChange={set("quality_tier")} />}</Field>
        <Field label="Speed tier" hint="1 is fastest.">{(p) => <Input {...p} inputMode="numeric" value={String(f.latency_tier)} onChange={set("latency_tier")} />}</Field>
        <Field label="Time limit, seconds">{(p) => <Input {...p} inputMode="decimal" value={String(f.timeout_s)} onChange={set("timeout_s")} />}</Field>
        <Checkbox className="sm:col-span-2" label="Switched on" hint="A provider outside this machine is used only after its data destination is approved as well." checked={Boolean(f.enabled)} onChange={(e) => setF({ ...f, enabled: e.target.checked })} data-testid="provider-enabled" />
      </div>
    </Dialog>
  );
}

function ProviderRow({ p, onEdit }: { p: Rec; onEdit: () => void }) {
  const path = { path: { provider_id: p.id as string } };
  const [result, setResult] = useState<Rec | null>(null);
  const [models, setModels] = useState<Rec | null>(null);
  const test = useAct(() => api.post<Rec>("/providers/{provider_id}/test", undefined, path), { success: (r) => (r.ok ? "The provider answered." : null), onDone: setResult });
  const discover = useAct(() => api.get<Rec>("/providers/{provider_id}/models", path), { invalidate: false, onDone: setModels });
  const approve = useAct((approved: boolean) => api.post("/providers/{provider_id}/destination", { approved }, path), { success: (_r, a) => (a ? "Destination approved." : "Approval withdrawn. The provider is no longer used.") });
  const toggle = useAct(() => api.patch("/providers/{provider_id}", { enabled: !p.enabled }, path), { success: p.enabled ? "Provider switched off." : "Provider switched on." });
  const remove = useAct(() => api.del("/providers/{provider_id}", path), { success: "Provider removed." });
  const health = (result ?? p.last_health ?? {}) as Rec;
  const local = p.privacy === "local";
  return (
    <Strip as="li" tone={p.usable ? "terrain" : p.enabled ? "caution" : "neutral"} data-testid="provider-row">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-2 font-semibold">
            {p.name}
            <Badge tone={p.usable ? "terrain" : "caution"}>{p.usable ? "In use" : `Not used: ${reasonText(p.blocked_reason) || "switched off"}`}</Badge>
            <Evidence label={p.evidence} live={p.live_verified} />
          </p>
          <p className="text-sm break-all text-ink-2">
            {humanize(p.kind)}
            {p.model ? `, model ${p.model}` : ""}, {PRIVACY_TEXT[p.privacy] ?? humanize(p.privacy)}. Sends to {p.effective_endpoint ?? "no address set"}.
          </p>
          <p className="text-sm text-ink-2">
            Credential {p.has_credential ? "set" : "not set"}. {local ? "Local destination: no approval needed." : p.data_destination_approved ? `Destination approved${p.sensitive_approved || p.privacy !== "public_cloud" ? "" : ", but not for personal career details"}.` : "Destination not approved: no candidate data is sent there."}
          </p>
          {health.checked_at || health.ok !== undefined ? (
            <p className="text-sm" data-testid="provider-health">
              Last connection test{health.checked_at ? ` ${fmtDateTime(health.checked_at)}` : ""}:{" "}
              {health.ok ? <span className="text-terrain">answered{health.latency_ms ? ` in ${fmtMs(health.latency_ms)}` : ""}</span> : <span className="text-alert">failed, {reasonText(health.reason) || `status ${health.status ?? "unknown"}`}</span>}
              {health.evidence ? <> (<Evidence label={health.evidence} />)</> : null}
            </p>
          ) : (
            <p className="text-sm text-ink-2">The connection has not been tested.</p>
          )}
          {models ? (
            <p className="text-sm break-words" data-testid="provider-models">
              {models.ok === false ? `Models could not be listed: ${reasonText(models.reason)}.` : `Models it offers: ${((models.models ?? []) as unknown[]).map((m) => (typeof m === "string" ? m : ((m as Rec).id ?? (m as Rec).name))).join(", ") || "none listed"}.`}
            </p>
          ) : null}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="primary" onClick={() => test.mutate()} busy={test.isPending} data-testid="provider-test">
            Test connection
          </Button>
          {p.capabilities?.model_discovery ? (
            <Button size="sm" onClick={() => discover.mutate()} busy={discover.isPending} data-testid="provider-discover">
              List models
            </Button>
          ) : null}
          {local ? null : p.data_destination_approved ? (
            <ConfirmButton label="Withdraw approval" confirmLabel="Withdraw approval" explain={`Stop sending any data to ${p.effective_endpoint}.`} onConfirm={() => approve.mutate(false)} busy={approve.isPending} testId="provider-revoke" />
          ) : (
            <ConfirmButton
              label="Approve destination"
              confirmLabel="Approve sending data there"
              explain={`Prompts built from your profile and postings may be sent to ${p.effective_endpoint} (${(PRIVACY_TEXT[p.privacy] ?? humanize(p.privacy)).toLowerCase()}). Confidential terms are masked first.`}
              onConfirm={() => approve.mutate(true)}
              busy={approve.isPending}
              variant="clearance"
              testId="provider-approve"
            />
          )}
          <Button size="sm" onClick={() => toggle.mutate()} busy={toggle.isPending} data-testid="provider-toggle">
            {p.enabled ? "Switch off" : "Switch on"}
          </Button>
          <Button size="sm" onClick={onEdit} data-testid="provider-edit">
            Edit
          </Button>
          <ConfirmButton label="Remove" confirmLabel="Remove provider" explain="The provider and its settings are removed. Recorded usage stays in the cost reports." onConfirm={() => remove.mutate()} busy={remove.isPending} />
        </div>
      </div>
    </Strip>
  );
}

function Routing({ catalog }: { catalog: Rec }) {
  const [route, setRoute] = useState("quality");
  const [sensitive, setSensitive] = useState(false);
  const q = useGet<Rec>("/providers/routing/preview", { query: { route, sensitive } });
  return (
    <Section title="Which provider would be used" lead="The order the gateway would try providers in, and why others are left out. Nothing is called to produce this.">
      <div className="mb-3 flex flex-wrap items-end gap-4">
        <Field label="Choose by" className="w-56">
          {(p) => (
            <Select {...p} value={route} onChange={(e) => setRoute(e.target.value)} data-testid="routing-route">
              {((catalog.routes ?? []) as string[]).map((r) => (
                <option key={r} value={r}>
                  {humanize(r)}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Checkbox label="The request contains sensitive data" checked={sensitive} onChange={(e) => setSensitive(e.target.checked)} data-testid="routing-sensitive" />
      </div>
      <p className="mb-3 text-sm text-ink-2">{(catalog.routing as Rec | undefined)?.[route]}.</p>
      <QueryState query={q} what="The routing preview" lines={3}>
        {(d) => (
          <div data-testid="routing-preview">
            {d.local_only ? (
              <Notice tone="caution" title="Local-only mode is on" className="mb-3">
                Only providers on this machine are used.
              </Notice>
            ) : null}
            {((d.order ?? []) as Rec[]).length ? (
              <ol className="list-decimal pl-6">
                {(d.order as Rec[]).map((o) => (
                  <li key={o.provider}>
                    <span className="font-semibold">{o.provider}</span> <span className="text-sm text-ink-2">({PRIVACY_TEXT[o.privacy] ?? humanize(o.privacy)}, quality tier {o.quality_tier}, speed tier {o.latency_tier}{o.price_per_mtok !== null && o.price_per_mtok !== undefined ? `, ${o.price_per_mtok} per million tokens` : ""})</span> <Evidence label={o.evidence} />
                  </li>
                ))}
              </ol>
            ) : (
              <Notice tone="caution" title="No provider would be used">
                Requests of this kind are answered by the built-in rules only, or refused with a clear message.
              </Notice>
            )}
            {((d.excluded ?? []) as Rec[]).length ? (
              <p className="mt-2 text-sm text-ink-2">Left out: {(d.excluded as Rec[]).map((e) => `${e.provider} (${reasonText(e.reason).toLowerCase()})`).join(", ")}.</p>
            ) : null}
          </div>
        )}
      </QueryState>
    </Section>
  );
}

export function Providers() {
  const providers = useGet<Rec[]>("/providers");
  const catalog = useGet<Rec>("/providers/catalog", undefined, { staleTime: 600_000 });
  const secrets = useGet<Rec[]>("/secrets");
  const [editing, setEditing] = useState<Rec | "new" | null>(null);
  return (
    <>
      {catalog.data ? (
        <Notice tone={catalog.data.model_calls === "live" ? "caution" : "neutral"} title={`Model calls on this installation: ${catalog.data.model_calls}`} className="mb-5">
          {catalog.data.model_calls === "sandbox" ? "Calls go to the bundled simulator only. No real provider is contacted and nothing is charged." : catalog.data.model_calls === "disabled" ? "No model is called. Everything is composed by the built-in rules." : "Calls reach the real providers you enable and approve below."}
        </Notice>
      ) : null}
      <QuickConnect />
      <Section
        title="Model providers"
        lead={
          <>
            A provider is used only when it is switched on, has what it needs, and (outside this machine) its data destination is approved. Credentials are kept as secret references under <Link href="/settings?tab=secrets">Settings</Link>.
          </>
        }
        actions={
          <Button variant="primary" onClick={() => setEditing("new")} disabled={!catalog.data} data-testid="provider-add">
            Add a provider
          </Button>
        }
      >
        <QueryState query={providers} what="Providers" empty={<EmptyState title="No provider configured">Without one, answers and documents are composed by the built-in rules only.</EmptyState>}>
          {(rows) => (
            <ul className="flex flex-col gap-2" data-testid="providers-list">
              {rows.map((p) => (
                <ProviderRow key={p.id} p={p} onEdit={() => setEditing(p)} />
              ))}
            </ul>
          )}
        </QueryState>
      </Section>
      {catalog.data ? <Routing catalog={catalog.data} /> : null}
      {catalog.data ? (
        <Section title="Supported kinds" lead="What each kind can do, and how far it has been verified in this repository. None is called live unless you configure it.">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm" data-testid="provider-kinds">
              <thead>
                <tr className="border-b border-rule text-xs text-ink-2">
                  <th className="px-2 py-1 font-semibold">Kind</th>
                  <th className="px-2 py-1 font-semibold">Can do</th>
                  <th className="px-2 py-1 font-semibold">Data goes to</th>
                  <th className="px-2 py-1 font-semibold">Verified</th>
                </tr>
              </thead>
              <tbody>
                {((catalog.data.kinds ?? []) as Rec[]).map((k) => (
                  <tr key={k.kind} className="border-b border-rule last:border-0">
                    <td className="px-2 py-1 font-semibold">{k.label}</td>
                    <td className="px-2 py-1">
                      {Object.entries((k.capabilities ?? {}) as Rec)
                        .filter(([key, v]) => v === true && key !== "notes")
                        .map(([key]) => humanize(key).toLowerCase())
                        .join(", ")}
                    </td>
                    <td className="px-2 py-1">{PRIVACY_TEXT[k.default_privacy] ?? humanize(k.default_privacy)}</td>
                    <td className="px-2 py-1">
                      <Evidence label={k.verification} live={k.live_verified} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <KeyValue className="mt-4" columns={2} items={((catalog.data.prompts ?? []) as Rec[]).map((p) => [p.key, `version ${p.version}, up to ${p.max_tokens} tokens${p.structured ? ", structured output" : ""}`])} />
        </Section>
      ) : null}
      {editing && catalog.data ? <ProviderDialog catalog={catalog.data} secrets={secrets.data ?? []} existing={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
    </>
  );
}
