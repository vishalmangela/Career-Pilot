"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Tabs } from "@/components/ui/dialog";
import { Badge, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { KeyValue, Meter, Panel } from "@/components/ui/layout";
import { SuggestWording } from "./suggest";
import { DocLinks } from "@/features/applications/parts";
import { cn, fmtDate, fmtDateTime, fmtNumber, fmtPct, humanize, plural, type Rec } from "@/lib/utils";

type Line = { text: string; fact_ids?: string[]; structural?: boolean };

function Linked({ line }: { line: Line }) {
  const n = line.fact_ids?.length ?? 0;
  if (line.structural) return null;
  return (
    <span className={cn("ml-2 text-xs whitespace-nowrap", n ? "text-terrain" : "text-alert")} title={n ? "Each claim is linked to facts you verified" : "No verified fact supports this line"}>
      {n ? `${n} verified fact${n === 1 ? "" : "s"}` : "no evidence"}
    </span>
  );
}

/** The resume as it will read, with the evidence count beside every claim. */
export function ResumeContent({ content }: { content: Rec }) {
  const lines = (k: string) => (content[k] ?? []) as Line[];
  return (
    <article className="rounded-md border border-rule bg-surface p-5 text-sm" data-testid="resume-content">
      <h3 className="text-xl">{content.name}</h3>
      <p className="text-ink-2">{content.headline}</p>
      <p className="mt-1 text-xs text-ink-2">{lines("contact").map((c) => c.text).join(", ")}</p>
      {lines("summary").length ? (
        <>
          <h4 className="mt-4 font-display font-semibold">Summary</h4>
          <ul className="mt-1 flex flex-col gap-1">
            {lines("summary").map((l, i) => (
              <li key={i}>
                {l.text}
                <Linked line={l} />
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {lines("competencies").length ? (
        <>
          <h4 className="mt-4 font-display font-semibold">Core competencies</h4>
          <p className="mt-1">{lines("competencies").map((l) => l.text).join(", ")}</p>
        </>
      ) : null}
      {((content.experience ?? []) as Rec[]).length ? (
        <>
          <h4 className="mt-4 font-display font-semibold">Experience</h4>
          {((content.experience ?? []) as Rec[]).map((e, i) => (
            <div key={i} className="mt-2">
              <p className="font-semibold">
                {e.title}, {e.employer}
                {e.location ? `, ${e.location}` : ""}
              </p>
              <p className="text-xs text-ink-2">
                {fmtDate(e.start, "?")} to {e.is_current ? "now" : fmtDate(e.end, "?")}
              </p>
              <ul className="mt-1 list-disc pl-5">
                {((e.bullets ?? []) as Line[]).map((b, j) => (
                  <li key={j}>
                    {b.text}
                    <Linked line={b} />
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </>
      ) : null}
      {(["highlights", "education", "certifications"] as const).map((k) =>
        lines(k).length ? (
          <div key={k}>
            <h4 className="mt-4 font-display font-semibold">{humanize(k)}</h4>
            <ul className="mt-1 list-disc pl-5">
              {lines(k).map((l, i) => (
                <li key={i}>
                  {l.text}
                  <Linked line={l} />
                </li>
              ))}
            </ul>
          </div>
        ) : null,
      )}
    </article>
  );
}

/** Parse-fidelity and content checks. Measurements, never a promise about any screening system. */
export function Reports({ rev }: { rev: Rec }) {
  const r = (rev.ats_report ?? {}) as Rec;
  const q = (rev.quality ?? {}) as Rec;
  const cov = (q.coverage ?? {}) as Rec;
  const missing = [...((cov.mandatory_missing ?? []) as string[]), ...((cov.preferred_missing ?? []) as string[])];
  const problems = [...((r.problems ?? []) as unknown[]), ...((r.pdf?.problems ?? []) as unknown[]), ...((r.docx?.problems ?? []) as unknown[])].map((p) => (typeof p === "string" ? p : JSON.stringify(p)));
  return (
    <div className="flex flex-col gap-4" data-testid="resume-reports">
      <Notice tone="caution" title="What these numbers are">
        {r.disclaimer ?? q.disclaimer ?? "Parse-fidelity and content-quality measurements only. They do not predict or guarantee selection by any applicant-tracking system or employer."}
      </Notice>
      <Panel>
        <h4 className="font-display font-semibold">Can the exported files be read back?</h4>
        <KeyValue
          className="mt-2"
          columns={3}
          items={[
            ["Overall", <Status key="s" value={r.status} label={r.status === "ok" ? "Read back correctly" : humanize(r.status ?? "not checked")} />],
            ["Fields found again in the PDF", `${r.fields_ok_pdf ?? "?"} of ${r.fields_total ?? "?"}`],
            ["Fields found again in the Word file", `${r.fields_ok_docx ?? "?"} of ${r.fields_total ?? "?"}`],
            ["Text matches the source", fmtPct(r.text_similarity, 1, "not measured")],
            ["Reading order kept", `PDF ${r.reading_order?.pdf ? "yes" : "no"}, Word ${r.reading_order?.docx ? "yes" : "no"}`],
            ["PDF", `${r.pdf?.page_count ?? "?"} page(s), smallest type ${r.pdf?.min_font_pt ?? "?"} pt, ${r.pdf?.images ?? 0} images, ${r.pdf?.hidden_text_spans ?? 0} hidden text spans`],
            ["Word file", `${r.docx?.paragraphs ?? "?"} paragraphs, ${r.docx?.tables ?? 0} tables, ${r.docx?.hidden_runs ?? 0} hidden runs`],
            ["Visual check of the Word file", r.visual?.docx_rendered ? "Rendered and compared" : (r.visual?.note ?? "Not rendered")],
          ]}
        />
        {problems.length ? (
          <ul className="mt-3 list-disc pl-5 text-sm text-alert">
            {problems.map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        ) : (
          <p className="mt-3 text-sm text-ink-2">No parsing problem was found.</p>
        )}
      </Panel>
      <Panel>
        <h4 className="font-display font-semibold">Content</h4>
        <div className="mt-2 grid gap-4 md:grid-cols-2">
          <div>
            <p className="text-sm">
              Claims with evidence: <span className="num font-semibold">{q.claims_with_evidence ?? "?"} of {q.claims_total ?? "?"}</span>
            </p>
            <Meter value={q.claims_with_evidence ?? 0} max={q.claims_total || 1} label="Claims linked to verified facts" tone={(q.unsupported_claims ?? []).length ? "alert" : "terrain"} />
            {((q.unsupported_claims ?? []) as unknown[]).length ? (
              <ul className="mt-2 list-disc pl-5 text-sm text-alert">
                {(q.unsupported_claims as unknown[]).map((c, i) => (
                  <li key={i}>{typeof c === "string" ? c : ((c as Rec).text ?? JSON.stringify(c))}</li>
                ))}
              </ul>
            ) : null}
          </div>
          <div>
            {cov.measured ? (
              <>
                <p className="text-sm">
                  Required terms of the posting covered: <span className="num font-semibold">{cov.mandatory_covered} of {cov.mandatory_total}</span>, preferred <span className="num font-semibold">{cov.preferred_covered} of {cov.preferred_total}</span>
                </p>
                <Meter value={cov.mandatory_covered ?? 0} max={cov.mandatory_total || 1} label="Required terms covered" />
                {missing.length ? <p className="mt-2 text-sm text-caution">Not covered: {missing.map(humanize).join(", ")}</p> : null}
                {cov.note ? <p className="mt-1 text-xs text-ink-2">{cov.note}</p> : null}
              </>
            ) : (
              <p className="text-sm text-ink-2">Coverage is measured only for a resume written for a specific posting.</p>
            )}
          </div>
        </div>
        <KeyValue
          className="mt-4"
          columns={3}
          items={[
            ["Words", fmtNumber(q.readability?.words)],
            ["Average sentence", `${fmtNumber(q.readability?.avg_sentence_words, 1)} words`],
            ["Reading ease (Flesch)", fmtNumber(q.readability?.flesch_reading_ease, 1)],
            ["Grammar checks", ((q.grammar?.issues ?? []) as unknown[]).length ? plural((q.grammar.issues as unknown[]).length, "issue") : "No issue found"],
            ["Repeated bullets", ((q.repetition?.duplicate_bullets ?? []) as unknown[]).length || "None"],
            ["Keyword stuffing", ((q.keyword_stuffing ?? []) as unknown[]).length ? (q.keyword_stuffing as unknown[]).map((k) => (typeof k === "string" ? k : JSON.stringify(k))).join(", ") : "None found"],
            ["Date errors", ((q.chronology?.errors ?? []) as unknown[]).length || "None"],
            ["Gaps over six months", ((q.chronology?.gaps_over_6_months ?? []) as unknown[]).length || "None"],
            ["Blocking problems", ((q.blocking ?? []) as unknown[]).length ? (q.blocking as unknown[]).map((k) => (typeof k === "string" ? k : JSON.stringify(k))).join("; ") : "None"],
          ]}
        />
        {q.grammar?.method ? <p className="mt-2 text-xs text-ink-2">Method: {q.grammar.method}</p> : null}
      </Panel>
    </div>
  );
}

/** Two revisions next to each other, section by section. */
export function DiffView({ resumeId, revisions }: { resumeId: string; revisions: Rec[] }) {
  const numbers = revisions.map((r) => r.revision_no as number).sort((x, y) => x - y);
  const [a, setA] = useState(numbers.length > 1 ? numbers[numbers.length - 2] : numbers[0]);
  const [b, setB] = useState(numbers[numbers.length - 1]);
  const [onlyChanged, setOnlyChanged] = useState(false);
  useEffect(() => {
    setA(numbers.length > 1 ? numbers[numbers.length - 2] : numbers[0]);
    setB(numbers[numbers.length - 1]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resumeId, numbers.length]);
  const q = useGet<Rec[]>("/studio/resumes/{resume_id}/diff", { path: { resume_id: resumeId }, query: { a, b } }, { enabled: a !== undefined && b !== undefined });
  const pick = (label: string, value: number, set: (n: number) => void, testId: string) => (
    <Field label={label} className="w-40">
      {(p) => (
        <Select {...p} value={String(value)} onChange={(e) => set(Number(e.target.value))} data-testid={testId}>
          {numbers.map((n) => (
            <option key={n} value={n}>
              Revision {n}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
  return (
    <div data-testid="resume-diff">
      <div className="mb-3 flex flex-wrap items-end gap-3">
        {pick("Left", a, setA, "diff-a")}
        {pick("Right", b, setB, "diff-b")}
        <label className="flex items-center gap-2 pb-2 text-sm">
          <input type="checkbox" className="h-4 w-4 accent-(--airway)" checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)} />
          Changed sections only
        </label>
      </div>
      {numbers.length < 2 ? <p className="mb-3 text-sm text-ink-2">This resume has one revision. Edit it or prepare it again to compare.</p> : null}
      <QueryState query={q} what="The comparison">
        {(sections) => {
          const shown = sections.filter((s) => !onlyChanged || s.changed);
          if (shown.length === 0) return <p className="text-sm text-ink-2">The two revisions are identical.</p>;
          return (
            <div className="flex flex-col gap-3">
              {shown.map((s) => (
                <section key={s.section} className="overflow-hidden rounded-md border border-rule bg-surface">
                  <h4 className="flex items-center justify-between border-b border-rule bg-sunken/60 px-3 py-1.5 text-sm font-semibold">
                    {humanize(s.section)}
                    <Badge tone={s.changed ? "caution" : "neutral"}>{s.changed ? "Changed" : "Same"}</Badge>
                  </h4>
                  <div className="grid grid-cols-2 text-sm">
                    {((s.rows ?? []) as Rec[]).map((row, i) => (
                      <div key={i} className="contents">
                        <div className={cn("border-r border-b border-rule px-3 py-1.5 break-words", row.op !== "equal" && row.left ? "bg-alert/10" : "", !row.left && "bg-sunken/40")}>
                          {row.op !== "equal" && row.left ? <span className="sr-only">Removed or changed: </span> : null}
                          {row.left ?? ""}
                        </div>
                        <div className={cn("border-b border-rule px-3 py-1.5 break-words", row.op !== "equal" && row.right ? "bg-terrain/10" : "", !row.right && "bg-sunken/40")}>
                          {row.op !== "equal" && row.right ? <span className="sr-only">Added or changed: </span> : null}
                          {row.right ?? ""}
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              ))}
            </div>
          );
        }}
      </QueryState>
    </div>
  );
}

/**
 * Wording editor. Lines keep the facts they are linked to; a new claim cannot be invented here, because
 * the server checks every changed line against verified facts before it stores the revision.
 */
export function ResumeEditor({ resumeId, content, onDone }: { resumeId: string; content: Rec; onDone: () => void }) {
  const [draft, setDraft] = useState<Rec>(() => JSON.parse(JSON.stringify(content)) as Rec);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const save = useAct(() => api.post<Rec>("/studio/resumes/{resume_id}/revisions", { content: draft, note }, { path: { resume_id: resumeId } }), {
    success: "Saved as a new revision. The earlier one is kept.",
    onDone,
    onError: (e) => {
      setProblem(e instanceof Error ? e.message : "The revision was refused.");
      return true;
    },
  });
  const setLine = (key: string, i: number, text: string) => setDraft((d) => ({ ...d, [key]: (d[key] as Line[]).map((l, j) => (j === i ? { ...l, text } : l)) }));
  const setBullet = (ei: number, bi: number, text: string) =>
    setDraft((d) => ({ ...d, experience: (d.experience as Rec[]).map((e, j) => (j === ei ? { ...e, bullets: (e.bullets as Line[]).map((b, k) => (k === bi ? { ...b, text } : b)) } : e)) }));
  const wording = [
    ...((draft.summary ?? []) as Line[]).map((line, i) => ({ line, set: (t: string) => setLine("summary", i, t) })),
    ...((draft.experience ?? []) as Rec[]).flatMap((e, ei) => ((e.bullets ?? []) as Line[]).map((line, bi) => ({ line, set: (t: string) => setBullet(ei, bi, t) }))),
  ];
  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        setProblem(null);
        save.mutate();
      }}
      data-testid="resume-editor"
    >
      <Notice title="You are editing wording, not facts">Numbers, employers and dates come from your verified facts. A line that states something no verified fact supports is refused when you save.</Notice>
      {problem ? <Notice tone="alert" title={problem} /> : null}
      <SuggestWording kind="resume" lines={wording.map((w) => w.line)} apply={(i, text) => wording[i]?.set(text)} />
      <Field label="Headline">{(p) => <Input {...p} value={draft.headline ?? ""} onChange={(e) => setDraft({ ...draft, headline: e.target.value })} data-testid="edit-headline" />}</Field>
      {((draft.summary ?? []) as Line[]).map((l, i) => (
        <Field key={i} label={`Summary line ${i + 1}`}>
          {(p) => <Textarea {...p} rows={2} value={l.text} onChange={(e) => setLine("summary", i, e.target.value)} />}
        </Field>
      ))}
      {((draft.experience ?? []) as Rec[]).map((e, ei) => (
        <fieldset key={ei} className="rounded-md border border-rule p-3">
          <legend className="px-1 text-sm font-semibold">
            {e.title}, {e.employer}
          </legend>
          <div className="flex flex-col gap-3">
            {((e.bullets ?? []) as Line[]).map((b, bi) => (
              <Field key={bi} label={`Bullet ${bi + 1}`}>
                {(p) => <Textarea {...p} rows={2} value={b.text} onChange={(ev) => setBullet(ei, bi, ev.target.value)} />}
              </Field>
            ))}
          </div>
        </fieldset>
      ))}
      <Field label="What you changed" optional hint="Shown in the list of revisions.">
        {(p) => <Input {...p} value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} data-testid="edit-note" />}
      </Field>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" busy={save.isPending} data-testid="edit-save">
          Save as a new revision
        </Button>
      </div>
    </form>
  );
}

export function ResumeDetail({ resume }: { resume: Rec }) {
  const [tab, setTab] = useState("read");
  const [revId, setRevId] = useState<string>(resume.current_revision.id);
  const [editing, setEditing] = useState(false);
  useEffect(() => {
    setRevId(resume.current_revision.id);
    setEditing(false);
  }, [resume.id, resume.current_revision.id]);
  const revisions = useGet<Rec[]>("/studio/resumes/{resume_id}/revisions", { path: { resume_id: resume.id } });
  const rev = useGet<Rec>("/studio/resume-revisions/{revision_id}", { path: { revision_id: revId } });
  const rollback = useAct((n: number) => api.post("/studio/resumes/{resume_id}/rollback/{revision_no}", undefined, { path: { resume_id: resume.id, revision_no: n } }), {
    success: (_r, n) => `Revision ${n} restored as a new revision.`,
  });
  const isCurrent = revId === resume.current_revision.id;
  return (
    <div data-testid="resume-detail">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="break-words">{resume.name}</h2>
          <p className="text-sm text-ink-2">
            {humanize(resume.variant_key)}, {humanize(resume.length).toLowerCase()}, {humanize(resume.kind).toLowerCase()}
          </p>
        </div>
        {!editing && isCurrent && rev.data && !rev.data.pinned ? (
          <Button onClick={() => { setTab("read"); setEditing(true); }} data-testid="resume-edit">
            Edit wording
          </Button>
        ) : null}
      </div>

      <QueryState query={revisions} what="Revisions">
        {(rows) => (
          <ul className="mb-4 flex flex-col divide-y divide-rule rounded-md border border-rule bg-surface" data-testid="resume-revisions" aria-label="Revisions">
            {rows.map((r) => (
              <li key={r.id} className={cn("flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm", r.id === revId && "bg-sunken/60")}>
                <button type="button" className="text-left font-semibold text-airway hover:underline" aria-current={r.id === revId ? "true" : undefined} onClick={() => { setRevId(r.id); setEditing(false); }}>
                  Revision {r.revision_no}
                  {r.id === resume.current_revision.id ? " (current)" : ""}
                </button>
                <span className="min-w-0 flex-1 text-ink-2">
                  {fmtDateTime(r.created_at)}, {String(r.created_by).startsWith("agent:") ? `written by ${humanize(String(r.created_by).slice(6)).toLowerCase()}` : String(r.created_by).startsWith("user:") ? "edited by you" : r.created_by}
                  {r.note ? `. ${r.note}` : ""}
                </span>
                <DocLinks rev={r} />
                {r.id !== resume.current_revision.id ? (
                  <ConfirmButton label="Restore" confirmLabel={`Restore revision ${r.revision_no}`} explain="A new revision is created with this content. Nothing is deleted." onConfirm={() => rollback.mutate(r.revision_no)} busy={rollback.isPending} variant="secondary" testId="resume-rollback" />
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </QueryState>

      {editing && rev.data ? (
        <ResumeEditor resumeId={resume.id} content={rev.data.content} onDone={() => setEditing(false)} />
      ) : (
        <Tabs
          label="Resume views"
          value={tab}
          onValueChange={setTab}
          tabs={[
            { value: "read", label: "Read", content: <QueryState query={rev} what="This revision">{(r) => <ResumeContent content={r.content} />}</QueryState> },
            { value: "compare", label: "Compare revisions", content: revisions.data ? <DiffView resumeId={resume.id} revisions={revisions.data} /> : null },
            { value: "checks", label: "Parse and content checks", content: <QueryState query={rev} what="The checks">{(r) => <Reports rev={r} />}</QueryState> },
          ]}
        />
      )}
    </div>
  );
}
