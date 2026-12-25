"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Badge, EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Field, FilterSelect, Input, Select, Textarea } from "@/components/ui/form";
import { Section, Strip } from "@/components/ui/layout";
import { fmtDate, fmtNumber, humanize, type Rec } from "@/lib/utils";

const PRACTICE = ["new", "practising", "confident", "needs_work"];
const PRIORITY_TONE: Record<string, "alert" | "caution" | "neutral"> = { critical: "alert", high: "caution", medium: "neutral", low: "neutral" };

function QuestionDetail({ id }: { id: string }) {
  const q = useGet<Rec>("/questions/{question_id}", { path: { question_id: id } });
  return (
    <QueryState query={q} what="The answer" lines={4}>
      {(d) => {
        const example = d.example as Rec | string | null;
        return (
          <div className="mt-2 flex flex-col gap-3 border-t border-rule pt-2 text-sm" data-testid="question-detail">
            <p className="text-ink-2">Why this may be asked: {d.rationale}</p>
            <div>
              <h4 className="font-semibold">Short answer</h4>
              <p className="whitespace-pre-wrap">{d.concise_answer || "No answer could be composed from your verified material."}</p>
            </div>
            {d.detailed_answer ? (
              <div>
                <h4 className="font-semibold">Detailed answer</h4>
                <p className="whitespace-pre-wrap">{d.detailed_answer}</p>
              </div>
            ) : null}
            {example && (typeof example === "string" ? example : Object.keys(example).length) ? (
              <div>
                <h4 className="font-semibold">Example</h4>
                {typeof example === "string" ? (
                  <p className="whitespace-pre-wrap">{example}</p>
                ) : (
                  <>
                    {example.label ? <Badge tone="caution">{String(example.label)}</Badge> : null}
                    <p className="whitespace-pre-wrap">{String(example.text ?? example.summary ?? "")}</p>
                  </>
                )}
              </div>
            ) : null}
            {d.uncertainty ? <Notice tone="caution">{d.uncertainty}</Notice> : null}
            {((d.keywords ?? []) as string[]).length ? (
              <p className="flex flex-wrap gap-1.5">
                {(d.keywords as string[]).map((k) => (
                  <Badge key={k} tone="airway">
                    {k}
                  </Badge>
                ))}
              </p>
            ) : null}
            {((d.follow_ups ?? []) as string[]).length ? (
              <div>
                <h4 className="font-semibold">Likely follow-ups</h4>
                <ul className="list-disc pl-5">
                  {(d.follow_ups as string[]).map((f) => (
                    <li key={f}>{f}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            {((d.mistakes ?? []) as string[]).length ? (
              <div>
                <h4 className="font-semibold">Mistakes to avoid</h4>
                <ul className="list-disc pl-5">
                  {(d.mistakes as string[]).map((f) => (
                    <li key={f}>{f}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            {((d.evidence ?? []) as Rec[]).length ? (
              <p className="text-xs text-ink-2">
                Built from: {(d.evidence as Rec[]).map((e) => `${humanize(String(e.type ?? "fact")).toLowerCase()}${e.title ? ` "${e.title}"` : e.excerpt ? ` "${String(e.excerpt).slice(0, 80)}"` : ""}`).join("; ")}
              </p>
            ) : (
              <p className="text-xs text-ink-2">No personal evidence is used in this answer.</p>
            )}
            {((d.references ?? []) as Rec[]).length ? <p className="text-xs text-ink-2">Sources: {(d.references as Rec[]).map((r) => r.title ?? r.name ?? r.url).join("; ")}</p> : null}
          </div>
        );
      }}
    </QueryState>
  );
}

function QuestionRow({ q }: { q: Rec }) {
  const [open, setOpen] = useState(false);
  const set = useAct((status: string) => api.patch("/questions/{question_id}", { status }, { path: { question_id: q.id } }));
  return (
    <Strip as="li" tone={q.practice_status === "confident" ? "terrain" : q.practice_status === "needs_work" ? "alert" : q.practice_status === "practising" ? "caution" : "neutral"} data-testid="question-row">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <button type="button" className="min-w-0 flex-1 text-left font-semibold text-airway hover:underline" aria-expanded={open} onClick={() => setOpen(!open)} data-testid="question-open">
          {q.text}
        </button>
        <label className="flex items-center gap-2 text-sm">
          <span className="sr-only">Practice status</span>
          <Select value={q.practice_status} onChange={(e) => set.mutate(e.target.value)} disabled={set.isPending} className="h-8 w-36 text-sm" data-testid="question-status">
            {PRACTICE.map((s) => (
              <option key={s} value={s}>
                {humanize(s)}
              </option>
            ))}
          </Select>
        </label>
      </div>
      <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-2">
        <Badge tone={PRIORITY_TONE[q.priority] ?? "neutral"}>{humanize(q.priority)} priority</Badge>
        {q.category_label}, {q.competency || humanize(q.topic)}
        {q.stale ? <Badge tone="caution">From an earlier version of the posting</Badge> : null}
      </p>
      {open ? <QuestionDetail id={q.id} /> : null}
    </Strip>
  );
}

export function Library({ appId, status }: { appId: string; status: Rec }) {
  const [category, setCategory] = useState("");
  const [priority, setPriority] = useState("");
  const [practice, setPractice] = useState("");
  const [search, setSearch] = useState("");
  const [term, setTerm] = useState("");
  const [shown, setShown] = useState(40);
  useEffect(() => {
    const t = setTimeout(() => setTerm(search.trim()), 250);
    return () => clearTimeout(t);
  }, [search]);
  useEffect(() => setShown(40), [category, priority, practice, term]);
  const meta = useGet<Rec>("/interview/meta", undefined, { staleTime: 600_000 });
  const q = useGet<Rec>("/applications/{application_id}/questions", { path: { application_id: appId }, query: { category: category || undefined, priority: priority || undefined, status: practice || undefined, q: term || undefined } });
  const build = useAct(() => api.post<Rec>("/applications/{application_id}/questions/build", { batch: 250 }, { path: { application_id: appId } }), {
    success: (r) => (r.complete ? `Library complete: ${r.total} questions.` : `${r.total} questions built, ${r.remaining} to go. Build again to continue.`),
  });
  const filtered = Boolean(category || priority || practice || term);
  return (
    <Section
      title="Question library"
      lead={q.data?.note ?? "Predicted questions for practice. They are not a statement of what will be asked."}
      actions={
        <Button onClick={() => build.mutate()} busy={build.isPending} variant={status?.complete ? "secondary" : "primary"} data-testid="library-build">
          {status?.total ? (status.complete ? "Rebuild the library" : "Continue building") : "Build the library"}
        </Button>
      }
    >
      <div className="mb-3 flex flex-wrap items-end gap-3">
        <Field label="Search questions" className="min-w-48 flex-1">
          {(p) => <Input {...p} type="search" value={search} onChange={(e) => setSearch(e.target.value)} maxLength={80} className="h-9 text-sm" data-testid="library-search" />}
        </Field>
        <FilterSelect label="Category" value={category} onChange={setCategory} testId="library-category" options={((meta.data?.categories ?? []) as Rec[]).map((c) => ({ value: c.key, label: c.label }))} />
        <FilterSelect label="Priority" value={priority} onChange={setPriority} testId="library-priority" options={["critical", "high", "medium", "low"].map((p) => ({ value: p, label: humanize(p) }))} />
        <FilterSelect label="Practice status" value={practice} onChange={setPractice} testId="library-practice" options={PRACTICE.map((p) => ({ value: p, label: humanize(p) }))} />
      </div>
      <QueryState
        query={q}
        what="The question library"
        isEmpty={(d) => d.total === 0}
        empty={
          filtered ? (
            <EmptyState title="No question matches">Change the search or the filters.</EmptyState>
          ) : (
            <EmptyState title="The library is not built yet" action={<Button variant="primary" onClick={() => build.mutate()} busy={build.isPending}>Build the library</Button>}>
              Questions are predicted from the posting, the documents sent and your verified facts.
            </EmptyState>
          )
        }
      >
        {(d) => (
          <>
            <p className="mb-2 text-sm text-ink-2" data-testid="library-count">
              {d.total} question{d.total === 1 ? "" : "s"}
              {Object.keys(d.by_category ?? {}).length > 1 ? `: ${Object.entries(d.by_category as Record<string, number>).map(([k, v]) => `${v} ${humanize(k).toLowerCase()}`).join(", ")}` : ""}
            </p>
            <ul className="flex flex-col gap-2" data-testid="library-list">
              {(d.items as Rec[]).slice(0, shown).map((x) => (
                <QuestionRow key={x.id} q={x} />
              ))}
            </ul>
            {d.total > shown ? (
              <div className="mt-3">
                <Button onClick={() => setShown((n) => n + 40)} data-testid="library-more">
                  Show 40 more
                </Button>
              </div>
            ) : null}
          </>
        )}
      </QueryState>
    </Section>
  );
}

function PracticeItem({ item }: { item: Rec }) {
  const [open, setOpen] = useState(false);
  const [answer, setAnswer] = useState("");
  const [self, setSelf] = useState("");
  const [result, setResult] = useState<Rec | null>(null);
  const attempt = useAct(() => api.post<Rec>("/practice/{item_id}/attempt", answer.trim() ? { answer } : { self_score: Number(self) }, { path: { item_id: item.id } }), {
    success: (r) => `Scored ${fmtNumber(r.score as number, 0)} of 100. Next review ${fmtDate((r.item as Rec).due_on)}.`,
    onDone: (r) => {
      setResult(r);
      setAnswer("");
      setSelf("");
    },
  });
  return (
    <Strip as="li" tone={item.status === "due" ? "caution" : "neutral"} data-testid="practice-item">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <p className="font-semibold">{item.prompt}</p>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-2">
            <Badge>{humanize(item.kind)}</Badge> {humanize(item.topic)}, due {fmtDate(item.due_on)}, review every {item.interval_days} day{item.interval_days === 1 ? "" : "s"}
            {item.last_score !== null && item.last_score !== undefined ? `, last score ${fmtNumber(item.last_score, 0)}` : ""} <Status value={item.status} />
          </p>
        </div>
        <Button size="sm" onClick={() => setOpen(!open)} aria-expanded={open} data-testid="practice-open">
          Practise
        </Button>
      </div>
      {open ? (
        <form
          className="mt-3 flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            attempt.mutate();
          }}
        >
          <Field label="Your answer" hint="It is scored and then discarded. The text is not stored.">
            {(p) => <Textarea {...p} rows={4} value={answer} onChange={(e) => setAnswer(e.target.value)} data-testid="practice-answer" />}
          </Field>
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Or score yourself, 0 to 100" className="w-56">
              {(p) => <Input {...p} inputMode="numeric" value={self} onChange={(e) => setSelf(e.target.value)} disabled={Boolean(answer.trim())} data-testid="practice-self" />}
            </Field>
            <Button type="submit" variant="primary" busy={attempt.isPending} disabled={!answer.trim() && self.trim() === ""} data-testid="practice-submit">
              Record this attempt
            </Button>
          </div>
          {result ? (
            <Notice title={`Scored ${fmtNumber(result.score, 0)} of 100 by ${result.scored_by === "self" ? "you" : "the evaluator"}`}>
              {result.evaluation
                ? `${((result.evaluation.notes ?? []) as string[]).join(" ")}${((result.evaluation.missing ?? []) as string[]).length ? ` Not covered: ${(result.evaluation.missing as string[]).join(", ")}.` : ""}`
                : "Your own score was recorded."}
            </Notice>
          ) : null}
        </form>
      ) : null}
    </Strip>
  );
}

export function Practice({ appId }: { appId: string }) {
  const [dueOnly, setDueOnly] = useState(true);
  const q = useGet<Rec>("/practice", { query: { application_id: appId, due_only: dueOnly } });
  return (
    <Section title="Practice plan" lead="Weak-area drills and questions to repeat, spaced so that each comes back just before you would forget it.">
      <label className="mb-3 flex items-center gap-2 text-sm">
        <input type="checkbox" className="h-4 w-4 accent-(--airway)" checked={dueOnly} onChange={(e) => setDueOnly(e.target.checked)} data-testid="practice-due-only" />
        Only what is due today
      </label>
      <QueryState
        query={q}
        what="The practice plan"
        isEmpty={(d) => (d.items as Rec[]).length === 0}
        empty={<EmptyState title={dueOnly ? "Nothing is due today" : "No practice plan yet"}>{dueOnly ? "Untick the box to see what is scheduled." : "Finish a mock interview to get a plan built from your weak areas."}</EmptyState>}
      >
        {(d) => (
          <ul className="flex flex-col gap-2" data-testid="practice-list">
            {(d.items as Rec[]).map((it) => (
              <PracticeItem key={it.id} item={it} />
            ))}
          </ul>
        )}
      </QueryState>
    </Section>
  );
}
