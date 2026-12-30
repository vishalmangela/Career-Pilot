"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select } from "@/components/ui/form";
import { Section } from "@/components/ui/layout";
import { humanize, type Rec } from "@/lib/utils";

/** Prices per million tokens, from the providers' price lists on 2026-12-31. They only drive the daily limit. */
const SERVICES = {
  openai: { label: "OpenAI (listening and answers)", company: "OpenAI", address: "https://api.openai.com/v1", auth: "bearer", model: "gpt-6.2-sol", priceIn: 2, priceOut: 10 },
  anthropic: { label: "Claude (answers and writing)", company: "Anthropic", address: "https://api.anthropic.com", auth: "api_key", model: "claude-opus-5-5", priceIn: 4, priceOut: 20 },
} as const;
type Service = keyof typeof SERVICES;

/** Store the key, set the provider up, approve its destination, allow the agents to use it, then test it. Safe to repeat. */
export async function connectService(service: Service, key: string, model: string, daily: number, personal: boolean) {
  const s = SERVICES[service];
  const named = (rows: Rec[], kind: string) => rows.find((r) => r.kind === kind && String(r.name).toLowerCase() === s.company.toLowerCase());
  // the approval below names the company, so it may only ever cover the company's own address
  const own = (row: Rec) => {
    if (row.effective_endpoint !== s.address) throw new Error(`The saved entry does not point to ${s.company}. Remove it, then connect again.`);
    return row;
  };
  const secret = await api.put<Rec>("/secrets", { name: `${s.company} key`, value: key });
  const settings = { name: s.company, secret_ref_id: secret.id, enabled: true, privacy: "public_cloud", endpoint: null, region: null, extra: {} };
  const provider = { ...settings, deployment: null, auth_type: s.auth, model, price_in_per_mtok: s.priceIn, price_out_per_mtok: s.priceOut, currency: "USD", budget_daily: daily };
  const old = named(await api.get<Rec[]>("/providers"), service);
  const saved = old ? await api.patch<Rec>("/providers/{provider_id}", provider, { path: { provider_id: old.id } }) : await api.post<Rec>("/providers", { ...provider, kind: service });
  const path = { path: { provider_id: own(saved).id as string } };
  await api.post("/providers/{provider_id}/destination", { approved: true, sensitive: personal }, path);
  const result = await api.post<Rec>("/providers/{provider_id}/test", undefined, path);
  if (!result.ok) return result;
  if (service === "openai") {
    const engine = named((await api.get<Rec>("/speech/engines")).engines as Rec[], "whisper");
    const row = engine ? await api.patch<Rec>("/speech/engines/{engine_id}", settings, { path: { engine_id: engine.id } }) : await api.post<Rec>("/speech/engines", { ...settings, kind: "whisper" });
    await api.post("/speech/engines/{engine_id}/destination", { approved: true }, { path: { engine_id: own(row).id as string } });
  }
  for (const a of await api.get<Rec[]>("/agents")) {
    if (a.engine === "hybrid" && !a.use_model) await api.patch("/agents/{agent_key}", { use_model: true }, { path: { agent_key: a.key as string } });
  }
  return result;
}

export function QuickConnect() {
  const [service, setService] = useState<Service>("openai");
  const [model, setModel] = useState<string>(SERVICES.openai.model);
  const [key, setKey] = useState("");
  const [daily, setDaily] = useState("2");
  const [personal, setPersonal] = useState(false);
  const [failed, setFailed] = useState<Rec | null>(null);
  const s = SERVICES[service];
  const connect = useAct(() => connectService(service, key.trim(), model.trim(), Number(daily), personal), {
    success: (r) => (r.ok ? `${s.company} is connected and answered.` : null),
    onDone: (r) => {
      setKey("");
      setFailed(r.ok ? null : r);
    },
  });
  return (
    <Section title="Connect an AI service" className="mt-0" lead="Paste your own key once. Everything else is set up for you.">
      <form
        className="grid items-end gap-4 rounded-md border border-rule bg-surface p-4 sm:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault();
          connect.mutate();
        }}
      >
        <Field label="Service">
          {(p) => (
            <Select
              {...p}
              value={service}
              onChange={(e) => {
                setService(e.target.value as Service);
                setModel(SERVICES[e.target.value as Service].model);
              }}
              data-testid="quick-service"
            >
              {Object.entries(SERVICES).map(([k, v]) => (
                <option key={k} value={k}>
                  {v.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Your API key">{(p) => <Input {...p} type="password" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" required data-testid="quick-key" />}</Field>
        <Field label="AI model">{(p) => <Input {...p} value={model} onChange={(e) => setModel(e.target.value)} required data-testid="quick-model" />}</Field>
        <Field label="Most to spend on text per day (US dollars)">{(p) => <Input {...p} type="number" min="0.1" step="0.1" value={daily} onChange={(e) => setDaily(e.target.value)} required data-testid="quick-daily" />}</Field>
        <Checkbox
          className="sm:col-span-2"
          label={`Allow my career details and interview questions to be sent to ${s.company}`}
          hint="Needed for AI wording in interview answers, the assistant, and suggestions for your resume and letters. Without it, only the built-in rules are used."
          checked={personal}
          onChange={(e) => setPersonal(e.target.checked)}
          data-testid="quick-personal"
        />
        <p className="text-sm text-ink-2 sm:col-span-2">
          By connecting, you allow CareerPilot to use {s.company}, which charges your account{service === "openai" ? ", and to send it interview audio you agreed to capture" : ""}. The key is stored encrypted.
          {service === "openai" ? " The daily limit does not cover audio." : ""}
        </p>
        <Button type="submit" variant="primary" busy={connect.isPending} data-testid="quick-connect">
          Connect
        </Button>
      </form>
      {failed ? (
        <Notice tone="alert" title={`${s.company} did not accept the connection`} className="mt-3">
          Reason: {humanize(String(failed.reason ?? failed.status ?? "unknown"))}. Check the key and the model, then connect again.
        </Notice>
      ) : null}
    </Section>
  );
}
