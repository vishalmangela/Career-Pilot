"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { problemText, useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Textarea } from "@/components/ui/form";
import { Section } from "@/components/ui/layout";
import { fmtMs, fmtNumber, type Rec } from "@/lib/utils";
import { reasonText } from "./providers";

const MAX_PROVIDERS = 6;

/** The same prompt sent to several configured providers, side by side: answer, time, tokens and estimated cost. */
export function Compare() {
  const providers = useGet<Rec[]>("/providers");
  const [prompt, setPrompt] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const [sensitive, setSensitive] = useState(false);
  const [maxTokens, setMaxTokens] = useState("200");
  const [result, setResult] = useState<Rec | null>(null);
  const tokens = Number(maxTokens);
  const tokensOk = Number.isInteger(tokens) && tokens >= 16 && tokens <= 400;
  const run = useAct(() => api.post<Rec>("/providers/compare", { prompt: prompt.trim(), providers: chosen, sensitive, max_tokens: tokens }), {
    invalidate: false,
    onDone: setResult,
    onError: () => {
      setResult(null);
      return false;
    },
  });
  return (
    <Section title="Compare providers" className="mt-0" lead="Send one prompt to up to six configured providers and read the answers side by side. Each call is recorded and counts against that provider's budget.">
      <QueryState query={providers} what="Providers" empty={<EmptyState title="No provider configured">Add a provider on the first tab, then compare here.</EmptyState>}>
        {(rows) => {
          const usable = rows.filter((p) => p.usable);
          return (
            <form
              className="grid gap-4"
              onSubmit={(e) => {
                e.preventDefault();
                run.mutate();
              }}
            >
              <Field label="Prompt" hint="Do not paste anything you would not send to every provider you tick below.">
                {(p) => <Textarea {...p} rows={4} value={prompt} onChange={(e) => setPrompt(e.target.value)} maxLength={4000} data-testid="compare-prompt" />}
              </Field>
              <fieldset>
                <legend className="mb-1 text-sm font-semibold">Providers</legend>
                <div className="flex flex-col gap-1" data-testid="compare-providers">
                  {rows.map((p) => {
                    const name = String(p.name);
                    const on = chosen.includes(name);
                    return (
                      <Checkbox
                        key={name}
                        label={`${name} (${p.model ?? "no model set"})`}
                        hint={p.usable ? undefined : `Cannot be used: ${reasonText(p.blocked_reason).toLowerCase()}`}
                        checked={on}
                        disabled={!p.usable || (!on && chosen.length >= MAX_PROVIDERS)}
                        onChange={(e) => setChosen(e.target.checked ? [...chosen, name] : chosen.filter((c) => c !== name))}
                        data-testid={`compare-pick-${name}`}
                      />
                    );
                  })}
                </div>
                {usable.length === 0 ? <p className="mt-1 text-sm text-ink-2">No provider can be used right now. Check the reasons on the first tab.</p> : null}
              </fieldset>
              <div className="flex flex-wrap items-end gap-4">
                <Field label="Longest answer (tokens)" hint="Between 16 and 400." error={maxTokens && !tokensOk ? "Enter a whole number between 16 and 400." : null} className="w-56">
                  {(p) => <Input {...p} inputMode="numeric" value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} data-testid="compare-max-tokens" />}
                </Field>
                <Checkbox label="The prompt contains sensitive data" hint="Providers that may not receive sensitive data are skipped." checked={sensitive} onChange={(e) => setSensitive(e.target.checked)} data-testid="compare-sensitive" />
              </div>
              <div>
                <Button type="submit" variant="primary" busy={run.isPending} disabled={!prompt.trim() || chosen.length === 0 || !tokensOk} data-testid="compare-run">
                  Compare
                </Button>
              </div>
            </form>
          );
        }}
      </QueryState>
      {run.isError ? (
        <Notice tone="alert" className="mt-4" title="The comparison could not be run">
          {problemText(run.error)}
        </Notice>
      ) : null}
      {result ? (
        <div className="mt-5" data-testid="compare-results">
          <p className="mb-3 text-sm text-ink-2">
            {result.note} Prompt version <code className="text-xs">{result.prompt_version}</code>.
          </p>
          <ul className="grid gap-3 lg:grid-cols-2">
            {((result.results ?? []) as Rec[]).map((r) => (
              <li key={r.provider} className="rounded-md border border-rule bg-surface p-4" data-testid="compare-result">
                <p className="flex flex-wrap items-center gap-2 font-semibold">
                  {r.provider}
                  <Status value={r.status} />
                  {r.model ? <code className="text-xs font-normal text-ink-2">{r.model}</code> : null}
                </p>
                {r.status === "ok" ? (
                  <>
                    <p className="mt-2 text-sm break-words whitespace-pre-wrap" data-testid="compare-text">
                      {r.text}
                    </p>
                    <p className="mt-2 text-xs text-ink-2">
                      {fmtMs(r.latency_ms)}, {fmtNumber(r.tokens_in)} tokens in, {fmtNumber(r.tokens_out)} out{r.usage_estimated ? " (estimated)" : ""}, cost {r.currency ?? ""} {fmtNumber(r.cost, 5)}
                      {r.cost_estimated ? " (estimated from the prices you entered)" : ""}
                      {r.finish_reason && r.finish_reason !== "stop" ? `, stopped because: ${r.finish_reason}` : ""}.
                    </p>
                  </>
                ) : (
                  <p className="mt-2 text-sm text-alert">{r.error ?? r.detail ?? reasonText(r.reason ?? r.status)}</p>
                )}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </Section>
  );
}
