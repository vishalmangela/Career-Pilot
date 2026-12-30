"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { KeyValue, PageHeader, Panel, Strip } from "@/components/ui/layout";
import { matches } from "@/components/ui/table";
import { SuggestWording } from "@/features/studio/suggest";
import { DocLinks } from "@/features/applications/parts";
import { cn, fmtDateTime, fmtNumber, humanize, plural, relTime, type Rec } from "@/lib/utils";

type Line = { text: string; fact_ids?: string[]; structural?: boolean };

function Generate({ onCreated }: { onCreated: (id: string) => void }) {
  const jobs = useGet<{ items: Rec[] }>("/jobs", { query: { limit: 100, sort: "score" } });
  const [jobId, setJobId] = useState("");
  const [recipient, setRecipient] = useState("");
  const gen = useAct(() => api.post<Rec>("/studio/letters", { job_id: jobId, recipient_name: recipient || null }), {
    success: "Letter written from your verified facts.",
    onDone: (r) => onCreated(r.id as string),
  });
  return (
    <form
      className="grid items-end gap-4 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_auto]"
      onSubmit={(e) => {
        e.preventDefault();
        gen.mutate();
      }}
      data-testid="letter-form"
    >
      <Field label="Posting" hint={jobs.isError ? "Postings could not be loaded. Reload the page." : jobs.data && jobs.data.items.length === 0 ? "Import a posting first." : undefined}>
        {(p) => (
          <Select {...p} value={jobId} onChange={(e) => setJobId(e.target.value)} required data-testid="letter-job">
            <option value="">Choose a posting</option>
            {(jobs.data?.items ?? []).map((j) => (
              <option key={j.id} value={j.id}>
                {j.title}, {j.employer}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Addressed to" optional hint="Leave empty to address the hiring team.">
        {(p) => <Input {...p} value={recipient} onChange={(e) => setRecipient(e.target.value)} maxLength={120} />}
      </Field>
      <Button type="submit" variant="primary" busy={gen.isPending} disabled={!jobId} data-testid="letter-generate">
        Write letter
      </Button>
    </form>
  );
}

function LetterText({ content }: { content: Rec }) {
  return (
    <article className="max-w-[70ch] rounded-md border border-rule bg-surface p-5 text-sm" data-testid="letter-content">
      <p className="font-semibold">{content.name}</p>
      <p className="text-xs text-ink-2">{((content.contact ?? []) as Line[]).map((c) => c.text).join(", ")}</p>
      <p className="mt-3 text-ink-2">{content.date_line}</p>
      <p className="mt-3">{content.salutation}</p>
      {((content.paragraphs ?? []) as Line[]).map((p, i) => (
        <p key={i} className="mt-3">
          {p.text}
          {p.structural ? null : (
            <span className={cn("ml-2 text-xs whitespace-nowrap", p.fact_ids?.length ? "text-terrain" : "text-alert")}>{p.fact_ids?.length ? plural(p.fact_ids.length, "verified fact") : "no evidence"}</span>
          )}
        </p>
      ))}
      <p className="mt-3">{content.closing}</p>
      <p>{content.name}</p>
    </article>
  );
}

function Editor({ letterId, content, onDone }: { letterId: string; content: Rec; onDone: () => void }) {
  const [draft, setDraft] = useState<Rec>(() => JSON.parse(JSON.stringify(content)) as Rec);
  const [problem, setProblem] = useState<string | null>(null);
  const save = useAct(() => api.post("/studio/letters/{letter_id}/revisions", { content: draft, note: "" }, { path: { letter_id: letterId } }), {
    success: "Saved as a new revision. The earlier one is kept.",
    onDone,
    onError: (e) => {
      setProblem(e instanceof Error ? e.message : "The revision was refused.");
      return true;
    },
  });
  return (
    <form
      className="flex max-w-[80ch] flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        setProblem(null);
        save.mutate();
      }}
      data-testid="letter-editor"
    >
      <Notice title="You are editing wording, not facts">A paragraph that states something no verified fact supports is refused when you save.</Notice>
      {problem ? <Notice tone="alert" title={problem} /> : null}
      <SuggestWording
        kind="letter"
        lines={(draft.paragraphs ?? []) as Line[]}
        apply={(i, text) => setDraft((d) => ({ ...d, paragraphs: (d.paragraphs as Line[]).map((x, j) => (j === i ? { ...x, text } : x)) }))}
      />
      <Field label="Salutation">{(p) => <Input {...p} value={draft.salutation ?? ""} onChange={(e) => setDraft({ ...draft, salutation: e.target.value })} data-testid="letter-salutation" />}</Field>
      {((draft.paragraphs ?? []) as Line[]).map((para, i) => (
        <Field key={i} label={`Paragraph ${i + 1}`}>
          {(p) => <Textarea {...p} rows={3} value={para.text} onChange={(e) => setDraft({ ...draft, paragraphs: (draft.paragraphs as Line[]).map((x, j) => (j === i ? { ...x, text: e.target.value } : x)) })} />}
        </Field>
      ))}
      <Field label="Closing">{(p) => <Input {...p} value={draft.closing ?? ""} onChange={(e) => setDraft({ ...draft, closing: e.target.value })} />}</Field>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" busy={save.isPending} data-testid="letter-save">
          Save as a new revision
        </Button>
      </div>
    </form>
  );
}

function LetterDetail({ letter }: { letter: Rec }) {
  const revisions = useGet<Rec[]>("/studio/letters/{letter_id}/revisions", { path: { letter_id: letter.id }, query: { full: true } });
  const [revId, setRevId] = useState<string>(letter.current_revision.id);
  const [editing, setEditing] = useState(false);
  useEffect(() => {
    setRevId(letter.current_revision.id);
    setEditing(false);
  }, [letter.id, letter.current_revision.id]);
  const rollback = useAct((n: number) => api.post("/studio/letters/{letter_id}/rollback/{revision_no}", undefined, { path: { letter_id: letter.id, revision_no: n } }), {
    success: (_r, n) => `Revision ${n} restored as a new revision.`,
  });
  const regenerate = useAct(() => api.post("/studio/letters", { job_id: letter.job_id, letter_id: letter.id }), { success: "Written again as a new revision." });
  return (
    <div data-testid="letter-detail">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="break-words">{letter.name}</h2>
          <p className="text-sm text-ink-2">
            {letter.job_id ? <Link href={`/jobs/${letter.job_id}`}>Open the posting</Link> : "No posting"}
            {letter.application_id ? (
              <>
                {" "}
                or <Link href={`/applications/${letter.application_id}`}>the application</Link>
              </>
            ) : null}
          </p>
        </div>
        {!editing && !letter.current_revision.pinned ? (
          <div className="flex gap-2">
            <Button onClick={() => regenerate.mutate()} busy={regenerate.isPending} data-testid="letter-regenerate">
              Write again
            </Button>
            <Button onClick={() => { setRevId(letter.current_revision.id); setEditing(true); }} data-testid="letter-edit">
              Edit wording
            </Button>
          </div>
        ) : null}
      </div>
      {letter.current_revision.pinned ? <Notice className="mb-3" title="This letter was approved or sent with an application">It is pinned and cannot change. Write a new letter to start again.</Notice> : null}
      <QueryState query={revisions} what="Revisions">
        {(rows) => {
          const rev = rows.find((r) => r.id === revId) ?? rows[0];
          const q = (rev?.quality ?? {}) as Rec;
          const grammar = (Array.isArray(q.grammar) ? q.grammar : (q.grammar?.issues ?? [])) as unknown[];
          return (
            <>
              <ul className="mb-4 flex flex-col divide-y divide-rule rounded-md border border-rule bg-surface" data-testid="letter-revisions" aria-label="Revisions">
                {rows.map((r) => (
                  <li key={r.id} className={cn("flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm", r.id === rev?.id && "bg-sunken/60")}>
                    <button type="button" className="text-left font-semibold text-airway hover:underline" aria-current={r.id === rev?.id ? "true" : undefined} onClick={() => { setRevId(r.id); setEditing(false); }}>
                      Revision {r.revision_no}
                      {r.id === letter.current_revision.id ? " (current)" : ""}
                    </button>
                    <span className="min-w-0 flex-1 text-ink-2">
                      {fmtDateTime(r.created_at)}, {String(r.created_by).startsWith("agent:") ? `written by ${humanize(String(r.created_by).slice(6)).toLowerCase()}` : "edited by you"}
                    </span>
                    <DocLinks rev={r} />
                    {r.id !== letter.current_revision.id && !letter.current_revision.pinned ? (
                      <ConfirmButton label="Restore" confirmLabel={`Restore revision ${r.revision_no}`} explain="A new revision is created with this content. Nothing is deleted." onConfirm={() => rollback.mutate(r.revision_no)} busy={rollback.isPending} variant="secondary" testId="letter-rollback" />
                    ) : null}
                  </li>
                ))}
              </ul>
              {!rev ? null : editing ? (
                <Editor letterId={letter.id} content={rev.content} onDone={() => setEditing(false)} />
              ) : (
                <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_18rem]">
                  <LetterText content={rev.content} />
                  <Panel>
                    <h3 className="mb-2 text-base">Checks</h3>
                    <KeyValue
                      items={[
                        ["Words", fmtNumber(q.words)],
                        ["Average sentence", `${fmtNumber(q.readability?.avg_sentence_words, 1)} words`],
                        ["Reading ease (Flesch)", fmtNumber(q.readability?.flesch_reading_ease, 1)],
                        ["Grammar checks", grammar.length ? plural(grammar.length, "issue") : "No issue found"],
                        ["Exported files", <Status key="e" value={q.export?.status} label={q.export?.status === "ok" ? "Read back correctly" : humanize(q.export?.status ?? "not checked")} />],
                        ["Pages", q.export?.pdf?.page_count ?? "?"],
                      ]}
                    />
                    {q.export?.disclaimer ? <p className="mt-3 text-xs text-ink-2">{q.export.disclaimer}</p> : null}
                  </Panel>
                </div>
              )}
            </>
          );
        }}
      </QueryState>
    </div>
  );
}

export default function LettersPage() {
  const letters = useGet<Rec[]>("/studio/letters");
  const [selected, setSelected] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  useEffect(() => {
    if (!selected && letters.data?.length) setSelected(letters.data[0].id);
  }, [selected, letters.data]);
  const current = letters.data?.find((l) => l.id === selected) ?? null;
  const shown = (letters.data ?? []).filter((l) => !search.trim() || matches(l.name, search));
  return (
    <>
      <PageHeader title="Letters" lead="Cover letters are written for one posting from facts you verified. Every revision is kept and can be restored." />
      <Panel className="mb-8">
        <h2 className="mb-3 text-lg">Write a letter</h2>
        <Generate onCreated={setSelected} />
      </Panel>
      <div className="grid gap-8 xl:grid-cols-[22rem_minmax(0,1fr)]">
        <div>
          <Field label="Search letters" className="mb-3">
            {(p) => <Input {...p} type="search" value={search} onChange={(e) => setSearch(e.target.value)} className="h-9 text-sm" data-testid="letters-search" />}
          </Field>
          <QueryState query={letters} what="Your letters" empty={<EmptyState title="No letter yet">Choose a posting above to write the first one.</EmptyState>}>
            {() =>
              shown.length === 0 ? (
                <EmptyState title="No letter matches">Change the search.</EmptyState>
              ) : (
                <ul className="flex flex-col gap-2" data-testid="letters-list">
                  {shown.map((l) => (
                    <Strip as="li" key={l.id} tone={l.id === selected ? "airway" : "neutral"} className={cn(l.id === selected && "border-airway")}>
                      <button type="button" className="w-full text-left" onClick={() => setSelected(l.id)} aria-current={l.id === selected ? "true" : undefined} data-testid="letter-row">
                        <span className="block font-semibold break-words text-airway">{l.name}</span>
                        <span className="block text-sm text-ink-2">
                          Revision {l.current_revision.revision_no}, updated {relTime(l.updated_at)}
                        </span>
                      </button>
                      {l.current_revision.pinned ? <Status value="approved" label="In use by an application" className="mt-2" /> : null}
                    </Strip>
                  ))}
                </ul>
              )
            }
          </QueryState>
        </div>
        <div className="min-w-0">{current ? <LetterDetail letter={current} /> : null}</div>
      </div>
    </>
  );
}
