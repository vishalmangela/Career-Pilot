"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { EmptyState, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Field, FilterSelect, Input, Select } from "@/components/ui/form";
import { PageHeader, Panel, Strip } from "@/components/ui/layout";
import { matches } from "@/components/ui/table";
import { ResumeDetail } from "@/features/studio/resume";
import { cn, humanize, relTime, type Rec } from "@/lib/utils";

function Generate({ variants, onCreated }: { variants: Rec; onCreated: (id: string) => void }) {
  const jobs = useGet<{ items: Rec[] }>("/jobs", { query: { limit: 100, sort: "score" } });
  const [variant, setVariant] = useState<string>((variants.variants as Rec[])[0]?.key ?? "cloud_ops_head");
  const [length, setLength] = useState("two_page");
  const [jobId, setJobId] = useState("");
  const [name, setName] = useState("");
  const gen = useAct(() => api.post<Rec>("/studio/resumes", { variant_key: variant, length, job_id: jobId || null, name: name || null }), {
    success: "Resume written from your verified facts.",
    onDone: (r) => onCreated((r.resume_id ?? r.id) as string),
  });
  const chosen = (variants.variants as Rec[]).find((v) => v.key === variant);
  return (
    <form
      className="grid items-end gap-4 md:grid-cols-2 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,0.8fr)_minmax(0,1.5fr)_minmax(0,1fr)_auto]"
      onSubmit={(e) => {
        e.preventDefault();
        gen.mutate();
      }}
      data-testid="generate-form"
    >
      <Field label="Variant" hint={chosen ? `${chosen.descriptor}. Emphasises ${(chosen.topics as string[]).map((t) => humanize(t).toLowerCase()).join(", ")}.` : undefined}>
        {(p) => (
          <Select {...p} value={variant} onChange={(e) => setVariant(e.target.value)} data-testid="generate-variant">
            {(variants.variants as Rec[]).map((v) => (
              <option key={v.key} value={v.key}>
                {v.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Length">
        {(p) => (
          <Select {...p} value={length} onChange={(e) => setLength(e.target.value)} data-testid="generate-length">
            {(variants.lengths as string[]).map((l) => (
              <option key={l} value={l}>
                {humanize(l)}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Tailor to a posting" optional>
        {(p) => (
          <Select {...p} value={jobId} onChange={(e) => setJobId(e.target.value)}>
            <option value="">No posting: a master resume</option>
            {(jobs.data?.items ?? []).map((j) => (
              <option key={j.id} value={j.id}>
                {j.title}, {j.employer}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Name" optional>
        {(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />}
      </Field>
      <Button type="submit" variant="primary" busy={gen.isPending} data-testid="generate-resume">
        Write resume
      </Button>
    </form>
  );
}

export default function StudioPage() {
  const variants = useGet<Rec>("/studio/variants");
  const [kind, setKind] = useState("");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const resumes = useGet<Rec[]>("/studio/resumes", { query: { kind: kind || undefined } });
  const remove = useAct((id: string) => api.del("/studio/resumes/{resume_id}", { path: { resume_id: id } }), { success: "Resume deleted.", onDone: () => setSelected(null) });

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("resume");
    if (id) setSelected(id);
  }, []);
  useEffect(() => {
    if (!selected && resumes.data?.length) setSelected(resumes.data[0].id);
  }, [selected, resumes.data]);

  const current = resumes.data?.find((r) => r.id === selected) ?? null;
  const shown = (resumes.data ?? []).filter((r) => !search.trim() || matches(`${r.name} ${r.variant_key} ${r.length}`, search));
  const kinds = [...new Set((resumes.data ?? []).map((r) => r.kind as string))];

  return (
    <>
      <PageHeader title="Resume and ATS studio" lead="Resumes are written only from facts you verified and allowed in documents. Every revision is kept; you can compare any two and restore an earlier one." />
      <QueryState query={variants} what="Resume variants">
        {(v) => (
          <>
            <Notice tone="caution" className="mb-5" title="About the checks in this studio">
              {v.disclaimer}
            </Notice>
            <Panel className="mb-8">
              <h2 className="mb-3 text-lg">Write a resume</h2>
              <Generate variants={v} onCreated={setSelected} />
            </Panel>
          </>
        )}
      </QueryState>

      <div className="grid gap-8 xl:grid-cols-[22rem_minmax(0,1fr)]">
        <div>
          <div className="mb-3 flex flex-wrap items-end gap-3">
            <Field label="Search resumes" className="min-w-40 flex-1">
              {(p) => <Input {...p} type="search" value={search} onChange={(e) => setSearch(e.target.value)} className="h-9 text-sm" data-testid="resumes-search" />}
            </Field>
            <FilterSelect label="Kind" value={kind} onChange={setKind} testId="resumes-kind" options={(kind && !kinds.includes(kind) ? [kind, ...kinds] : kinds.length ? kinds : ["master", "tailored"]).map((k) => ({ value: k, label: humanize(k) }))} />
          </div>
          <QueryState query={resumes} what="Your resumes" empty={<EmptyState title="No resume yet">Choose a variant above. You need verified facts in your profile first.</EmptyState>}>
            {() =>
              shown.length === 0 ? (
                <EmptyState title="No resume matches">Change the search or the kind.</EmptyState>
              ) : (
                <ul className="flex flex-col gap-2" data-testid="resumes-list">
                  {shown.map((r) => (
                    <Strip as="li" key={r.id} tone={r.id === selected ? "airway" : "neutral"} className={cn(r.id === selected && "border-airway")}>
                      <button type="button" className="w-full text-left" onClick={() => setSelected(r.id)} aria-current={r.id === selected ? "true" : undefined} data-testid="resume-row">
                        <span className="block font-semibold break-words text-airway">{r.name}</span>
                        <span className="block text-sm text-ink-2">
                          {humanize(r.length)}, revision {r.current_revision.revision_no}, updated {relTime(r.updated_at)}
                        </span>
                      </button>
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        <Status value={r.current_revision.ats_status} label={r.current_revision.ats_status === "ok" ? "Reads back correctly" : `Parse check: ${humanize(r.current_revision.ats_status ?? "not run").toLowerCase()}`} />
                        {r.current_revision.pinned ? <Status value="approved" label="In use by an application" /> : <ConfirmButton label="Delete" confirmLabel="Delete resume" explain="The resume and all its revisions are removed." onConfirm={() => remove.mutate(r.id)} busy={remove.isPending} />}
                      </div>
                    </Strip>
                  ))}
                </ul>
              )
            }
          </QueryState>
        </div>
        <div className="min-w-0">{current ? <ResumeDetail resume={current} /> : resumes.data?.length ? <p className="text-sm text-ink-2">Choose a resume to read it.</p> : null}</div>
      </div>
    </>
  );
}
