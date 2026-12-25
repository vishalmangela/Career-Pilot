"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, EmptyState, Evidence, Notice, QueryState } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select } from "@/components/ui/form";
import { Section, Strip } from "@/components/ui/layout";
import { fmtDateTime, fmtMs, humanize, type Rec } from "@/lib/utils";
import { reasonText } from "./providers";

const PRIVACY_TEXT: Record<string, string> = { local: "Stays on this machine", private_cloud: "Private cloud you control", public_cloud: "Public cloud service" };

function capabilityText(c: Rec | undefined): string {
  if (!c) return "";
  const parts = [
    c.interim ? "interim text while you speak" : "final text only",
    c.word_times ? "word timings" : null,
    c.diarization ? "tells speakers apart" : null,
    c.vocabulary_hints ? "technical vocabulary hints" : null,
    c.local ? "runs offline" : null,
  ].filter(Boolean);
  return parts.join(", ");
}

function EngineDialog({ kinds, secrets, onClose }: { kinds: Rec[]; secrets: Rec[]; onClose: () => void }) {
  const [f, setF] = useState({ name: "", kind: String(kinds[0]?.kind ?? ""), endpoint: "", secret_ref_id: "", region: "", model: "", privacy: "public_cloud", timeout_s: "20", diarize: false });
  const kind = kinds.find((k) => k.kind === f.kind);
  const save = useAct(
    () =>
      api.post("/speech/engines", {
        name: f.name.trim(), kind: f.kind, endpoint: f.endpoint.trim() || null, secret_ref_id: f.secret_ref_id || null, region: f.region.trim() || null,
        model: f.model.trim() || null, privacy: f.privacy, timeout_s: Number(f.timeout_s) || 20, diarize: f.diarize, enabled: false,
      }),
    { success: "Speech engine added. It is switched off until you turn it on.", onDone: onClose },
  );
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title="Add a speech engine"
      description="An engine turns microphone audio into text for mock interviews and permitted live coaching. It is added switched off."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} disabled={!f.name.trim() || !f.kind} onClick={() => save.mutate()} data-testid="engine-save">
            Add engine
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Name">{(p) => <Input {...p} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} maxLength={120} data-testid="engine-name" />}</Field>
        <Field label="Kind">
          {(p) => (
            <Select {...p} value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })} data-testid="engine-kind">
              {kinds.map((k) => (
                <option key={k.kind} value={k.kind}>
                  {k.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
        {kind ? (
          <p className="text-sm text-ink-2 sm:col-span-2">
            {capabilityText(kind.capabilities as Rec)}. {kind.notes}
          </p>
        ) : null}
        <Field label="Address" optional hint={kind?.default_endpoint ? `Default: ${kind.default_endpoint}` : "Needed for self-hosted and custom engines."} className="sm:col-span-2">
          {(p) => <Input {...p} value={f.endpoint} onChange={(e) => setF({ ...f, endpoint: e.target.value })} inputMode="url" maxLength={500} data-testid="engine-endpoint" />}
        </Field>
        <Field label="Credential" optional hint={kind?.needs_credential ? "This kind needs one. Add it under Settings, Secrets." : "This kind needs none."}>
          {(p) => (
            <Select {...p} value={f.secret_ref_id} onChange={(e) => setF({ ...f, secret_ref_id: e.target.value })}>
              <option value="">None</option>
              {secrets.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Audio goes to">
          {(p) => (
            <Select {...p} value={f.privacy} onChange={(e) => setF({ ...f, privacy: e.target.value })}>
              {Object.entries(PRIVACY_TEXT).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Region" optional>{(p) => <Input {...p} value={f.region} onChange={(e) => setF({ ...f, region: e.target.value })} maxLength={40} />}</Field>
        <Field label="Model" optional>{(p) => <Input {...p} value={f.model} onChange={(e) => setF({ ...f, model: e.target.value })} maxLength={160} />}</Field>
        <Field label="Time limit, seconds">{(p) => <Input {...p} inputMode="decimal" value={f.timeout_s} onChange={(e) => setF({ ...f, timeout_s: e.target.value })} />}</Field>
        <Checkbox label="Tell speakers apart" hint="Only where the engine supports it." checked={f.diarize} onChange={(e) => setF({ ...f, diarize: e.target.checked })} />
      </div>
    </Dialog>
  );
}

function EngineRow({ e }: { e: Rec }) {
  const path = { path: { engine_id: e.id as string } };
  const [result, setResult] = useState<Rec | null>(null);
  const test = useAct(() => api.post<Rec>("/speech/engines/{engine_id}/test", undefined, path), { success: (r) => (r.ok ? "The engine answered." : null), onDone: setResult });
  const approve = useAct((approved: boolean) => api.post("/speech/engines/{engine_id}/destination", { approved }, path), { success: (_r, a) => (a ? "Destination approved." : "Approval withdrawn. No audio is sent there.") });
  const toggle = useAct(() => api.patch("/speech/engines/{engine_id}", { enabled: !e.enabled }, path), { success: e.enabled ? "Engine switched off." : "Engine switched on." });
  const remove = useAct(() => api.del("/speech/engines/{engine_id}", path), { success: "Engine removed." });
  const health = (result ?? e.last_health ?? {}) as Rec;
  const local = e.privacy === "local";
  return (
    <Strip as="li" tone={e.usable ? "terrain" : e.enabled ? "caution" : "neutral"} data-testid="engine-row">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-2 font-semibold">
            {e.name}
            <Badge tone={e.usable ? "terrain" : "caution"}>{e.usable ? "In use" : `Not used: ${reasonText(e.not_usable_because) || "switched off"}`}</Badge>
            <Evidence label={e.evidence} live={e.live_verified} />
          </p>
          <p className="text-sm break-all text-ink-2">
            {e.label ?? humanize(e.kind)}, {PRIVACY_TEXT[e.privacy] ?? humanize(e.privacy)}. Sends audio to {e.effective_endpoint ?? "nowhere outside this process"}.
          </p>
          <p className="text-sm text-ink-2">
            {capabilityText(e.capabilities as Rec)}. {local ? "Local destination: no approval needed." : e.data_destination_approved ? "Destination approved." : "Destination not approved: no audio is sent there."}
          </p>
          {health.checked_at || health.ok !== undefined ? (
            <p className="text-sm" data-testid="engine-health">
              Last connection test{health.checked_at ? ` ${fmtDateTime(health.checked_at)}` : ""}:{" "}
              {health.ok ? <span className="text-terrain">answered{health.latency_ms ? ` in ${fmtMs(health.latency_ms)}` : ""}</span> : <span className="text-alert">failed, {reasonText(health.reason) || String(health.detail ?? "no reason given")}</span>}
            </p>
          ) : (
            <p className="text-sm text-ink-2">The connection has not been tested.</p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => test.mutate()} busy={test.isPending} data-testid="engine-test">
            Test connection
          </Button>
          {!local ? (
            <Button size="sm" onClick={() => approve.mutate(!e.data_destination_approved)} busy={approve.isPending} data-testid="engine-approve">
              {e.data_destination_approved ? "Withdraw approval" : "Approve destination"}
            </Button>
          ) : null}
          <Button size="sm" onClick={() => toggle.mutate()} busy={toggle.isPending} data-testid="engine-toggle">
            {e.enabled ? "Switch off" : "Switch on"}
          </Button>
          <ConfirmButton label="Remove" confirmLabel="Remove engine" explain={`Remove ${e.name}? Sessions fall back to another engine or to typing.`} onConfirm={() => remove.mutate()} busy={remove.isPending} testId="engine-remove" />
        </div>
      </div>
    </Strip>
  );
}

export function SpeechEngines() {
  const engines = useGet<Rec>("/speech/engines");
  const catalog = useGet<Rec>("/speech", undefined, { staleTime: 600_000 });
  const secrets = useGet<Rec[]>("/secrets");
  const [adding, setAdding] = useState(false);
  const kinds = ((catalog.data?.kinds ?? []) as Rec[]).filter((k) => k.kind !== "builtin");
  return (
    <>
      <Section
        title="Speech engines"
        className="mt-0"
        lead="Used only when you start a mock voice interview or switch on live coaching with consent. Audio is not stored, and typing always works without any engine."
        actions={
          <Button variant="primary" onClick={() => setAdding(true)} disabled={!catalog.data} data-testid="engine-add">
            Add a speech engine
          </Button>
        }
      >
        <QueryState query={engines} what="Speech engines" isEmpty={(d) => ((d.engines ?? []) as Rec[]).length === 0} empty={<EmptyState title="No speech engine configured">Questions can still be typed or pasted. Add an engine to practise by voice.</EmptyState>}>
          {(d) => (
            <>
              {d.local_only ? (
                <Notice tone="caution" title="Local-only mode is on" className="mb-3">
                  Only engines on this machine are used.
                </Notice>
              ) : null}
              <ul className="flex flex-col gap-2" data-testid="engines-list">
                {((d.engines ?? []) as Rec[]).map((e) => (
                  <EngineRow key={e.id} e={e} />
                ))}
              </ul>
              <p className="mt-3 text-sm text-ink-2">{d.fallback}</p>
            </>
          )}
        </QueryState>
      </Section>
      {catalog.data ? (
        <Section title="Supported engines" lead="What each engine can do and how far it has been verified in this repository. Recognition quality has only been exercised with the bundled simulator.">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm" data-testid="engine-kinds">
              <thead>
                <tr className="border-b border-rule text-xs text-ink-2">
                  <th className="px-2 py-1 font-semibold">Engine</th>
                  <th className="px-2 py-1 font-semibold">Can do</th>
                  <th className="px-2 py-1 font-semibold">Languages</th>
                  <th className="px-2 py-1 font-semibold">Verified</th>
                </tr>
              </thead>
              <tbody>
                {((catalog.data.kinds ?? []) as Rec[]).map((k) => (
                  <tr key={k.kind} className="border-b border-rule align-top last:border-0">
                    <td className="px-2 py-1 font-semibold">{k.label}</td>
                    <td className="px-2 py-1">
                      {capabilityText(k.capabilities as Rec)}
                      {k.notes ? <span className="block text-xs text-ink-2">{k.notes}</span> : null}
                    </td>
                    <td className="px-2 py-1">{(((k.capabilities as Rec | undefined)?.languages ?? []) as string[]).join(", ")}</td>
                    <td className="px-2 py-1">
                      <Evidence label={k.evidence} live={k.live_verified} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>
      ) : null}
      {adding && catalog.data ? <EngineDialog kinds={kinds.length ? kinds : ((catalog.data.kinds ?? []) as Rec[])} secrets={secrets.data ?? []} onClose={() => setAdding(false)} /> : null}
    </>
  );
}
