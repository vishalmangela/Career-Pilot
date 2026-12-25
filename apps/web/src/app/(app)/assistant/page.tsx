"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { api } from "@/lib/api/client";
import { problemText, useAct, useGet } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Badge, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, Textarea } from "@/components/ui/form";
import { PageHeader, Panel, Section } from "@/components/ui/layout";
import { humanize, type Rec } from "@/lib/utils";

type Exchange = { id: number; question: string; answer?: Rec; error?: string };

/** Only in-app paths are followed; anything else in an answer is shown as text. */
function inApp(link: unknown): string | null {
  return typeof link === "string" && /^\/[a-z]/.test(link) && !link.startsWith("//") ? link : null;
}

function Answer({ a }: { a: Rec }) {
  const sources = (a.sources ?? []) as Rec[];
  const actions = (a.actions ?? []) as Rec[];
  const plan = (a.plan ?? []) as Rec[];
  return (
    <div data-testid="assistant-answer">
      {a.refused_action ? (
        <Notice tone="caution" title="The assistant did not do that" className="mb-3">
          It only reads your records. Use the links below to do it yourself.
        </Notice>
      ) : null}
      <p className="whitespace-pre-wrap">{a.answer}</p>
      {sources.length ? (
        <div className="mt-3">
          <h4 className="text-sm font-semibold">From your records</h4>
          <ul className="mt-1 flex flex-col gap-1 text-sm" data-testid="assistant-sources">
            {sources.map((s, i) => (
              <li key={`${s.id}-${i}`} className="flex flex-wrap items-baseline gap-2">
                <Badge>{humanize(s.type)}</Badge>
                {inApp(s.link) ? <Link href={inApp(s.link) as string}>{s.label}</Link> : <span>{s.label}</span>}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {actions.length ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {actions.map((x, i) =>
            inApp(x.link) ? (
              <LinkButton key={i} href={inApp(x.link) as string} size="sm">
                {x.label}
              </LinkButton>
            ) : null,
          )}
        </div>
      ) : null}
      <details className="mt-3 text-sm">
        <summary className="cursor-pointer text-ink-2">How this was answered</summary>
        <ul className="mt-1 flex flex-col gap-1">
          {plan.map((p, i) => (
            <li key={i} className="flex flex-wrap items-center gap-2">
              <Status value={p.status} /> {humanize(p.intent)}: read with <code>{p.tool}</code> ({humanize(p.capability).toLowerCase()}){p.note ? `. ${p.note}` : ""}
            </li>
          ))}
        </ul>
        <p className="mt-1 text-ink-2">
          {a.model?.used ? `Wording by ${a.model.provider ?? "a model"}; the facts come from the records above.` : `Composed by rules, no model (${humanize(a.model?.reason ?? a.engine).toLowerCase()}).`}
        </p>
      </details>
    </div>
  );
}

export default function AssistantPage() {
  const about = useGet<Rec>("/assistant", undefined, { staleTime: 600_000 });
  const [question, setQuestion] = useState("");
  const [withModel, setWithModel] = useState(false);
  const [log, setLog] = useState<Exchange[]>([]);
  const seq = useRef(0);
  const box = useRef<HTMLTextAreaElement | null>(null);
  const ask = useAct((v: { id: number; question: string }) => api.post<Rec>("/assistant/ask", { question: v.question, phrase_with_model: withModel }), {
    invalidate: false,
    onDone: (answer, v) => setLog((l) => l.map((e) => (e.id === v.id ? { ...e, answer } : e))),
    onError: (e) => {
      setLog((l) => l.map((x) => (x.answer || x.error ? x : { ...x, error: problemText(e) })));
      return true;
    },
  });
  const send = (text: string) => {
    const q = text.trim();
    if (!q || ask.isPending) return;
    const id = ++seq.current;
    setLog((l) => [...l, { id, question: q }]);
    setQuestion("");
    ask.mutate({ id, question: q });
  };
  return (
    <>
      <PageHeader title="AI assistant" lead="Ask about your own search in plain words. It reads your records and shows where each answer comes from. It cannot send, submit, approve or change anything." />
      <div className="grid gap-8 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="min-w-0">
          <ol className="flex flex-col gap-4" aria-live="polite" data-testid="assistant-log">
            {log.length === 0 ? (
              <li>
                <Panel>
                  <p className="font-semibold">Nothing asked yet.</p>
                  <p className="text-sm text-ink-2">Type a question below, or pick one from the list.</p>
                </Panel>
              </li>
            ) : null}
            {log.map((e) => (
              <li key={e.id} className="flex flex-col gap-2">
                <p className="self-end rounded-md border border-rule bg-sunken px-3 py-2 font-semibold" data-testid="assistant-question">
                  {e.question}
                </p>
                <Panel>
                  {e.answer ? <Answer a={e.answer} /> : e.error ? <Notice tone="alert" title="This question could not be answered">{e.error}</Notice> : <p className="text-ink-2">Reading your records.</p>}
                </Panel>
              </li>
            ))}
          </ol>
          <form
            className="mt-5 flex flex-col gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              send(question);
            }}
            data-testid="assistant-form"
          >
            <Field label="Your question">
              {(p) => (
                <Textarea
                  {...p}
                  ref={box}
                  rows={2}
                  value={question}
                  maxLength={1000}
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      send(question);
                    }
                  }}
                  data-testid="assistant-input"
                />
              )}
            </Field>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <Checkbox label="Let a model reword the answer" hint="Off: the answer is composed by rules. On: an approved provider may rephrase it; the facts stay the same." checked={withModel} onChange={(e) => setWithModel(e.target.checked)} />
              <Button type="submit" variant="primary" busy={ask.isPending} disabled={!question.trim()} data-testid="assistant-ask">
                Ask
              </Button>
            </div>
          </form>
        </div>
        <aside>
          <QueryState query={about} what="What the assistant can do" lines={6}>
            {(d) => (
              <>
                <Section title="It can answer" className="mt-0">
                  <ul className="flex flex-col gap-1" data-testid="assistant-suggestions">
                    {(d.can_answer as string[]).map((c) => (
                      <li key={c}>
                        <button type="button" className="text-left text-sm text-airway underline-offset-2 hover:underline" onClick={() => send(c.replace(/\s*\(.*\)$/, ""))} disabled={ask.isPending}>
                          {c.charAt(0).toUpperCase() + c.slice(1)}
                        </button>
                      </li>
                    ))}
                  </ul>
                </Section>
                <Section title="It cannot">
                  <ul className="list-disc pl-5 text-sm" data-testid="assistant-cannot">
                    {(d.cannot as string[]).map((c) => (
                      <li key={c}>{c.charAt(0).toUpperCase() + c.slice(1)}</li>
                    ))}
                  </ul>
                  <p className="mt-2 text-xs text-ink-2">At most {d.max_tool_calls} read steps for one question.</p>
                </Section>
              </>
            )}
          </QueryState>
        </aside>
      </div>
    </>
  );
}
