"use client";

import { useMemo, useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, FilterSelect, Input, Select, Textarea } from "@/components/ui/form";
import { DataTable, type Column } from "@/components/ui/table";
import { fmtDate, fmtDateTime, fmtPct, humanize, plural, type Rec } from "@/lib/utils";

export const FACT_TYPES = ["identity", "contact", "summary", "employment", "achievement", "metric", "education", "certification", "skill", "industry", "project", "award", "preference", "other"];
export const FACT_STATUSES = ["unverified", "verified", "conflicting", "expired", "rejected"];
export const CONFIDENTIALITY: Array<{ value: string; label: string; hint: string }> = [
  { value: "public", label: "Public", hint: "may appear in documents and be sent to a model provider" },
  { value: "restricted", label: "Restricted", hint: "may inform answers after names are removed" },
  { value: "confidential", label: "Confidential", hint: "never leaves this installation and never appears in answers" },
];

const STATUS_LABEL: Record<string, string> = {
  unverified: "Needs your verification",
  verified: "Verified",
  conflicting: "Contradicts another fact",
  expired: "Expired",
  rejected: "Rejected",
};

const factSchema = z.object({
  fact_type: z.string().min(1),
  title: z.string().trim().min(1, "Give the fact a short title.").max(300),
  statement: z.string().trim().min(1, "Write the fact as you would state it.").max(4000),
  topic: z.string().trim().max(80).optional(),
  start_date: z.string().optional(),
  end_date: z.string().optional(),
  expires_on: z.string().optional(),
  is_current: z.boolean(),
  confidentiality: z.string(),
  reason: z.string().max(300).optional(),
});
type FactValues = z.infer<typeof factSchema>;

function FactForm({ fact, onClose }: { fact: Rec | null; onClose: () => void }) {
  const form = useForm<FactValues>({
    resolver: zodResolver(factSchema),
    defaultValues: {
      fact_type: fact?.fact_type ?? "achievement",
      title: fact?.title ?? "",
      statement: fact?.statement ?? "",
      topic: fact?.topic ?? "",
      start_date: fact?.start_date ?? "",
      end_date: fact?.end_date ?? "",
      expires_on: fact?.expires_on ?? "",
      is_current: fact?.is_current ?? false,
      confidentiality: fact?.confidentiality ?? "restricted",
      reason: "",
    },
  });
  const save = useAct(
    (v: FactValues) => {
      const body = {
        title: v.title,
        statement: v.statement,
        topic: v.topic || null,
        start_date: v.start_date || null,
        end_date: v.end_date || null,
        expires_on: v.expires_on || null,
        is_current: v.is_current,
        confidentiality: v.confidentiality,
      };
      return fact ? api.patch("/profile/facts/{fact_id}", { ...body, reason: v.reason ?? "" }, { path: { fact_id: fact.id } }) : api.post("/profile/facts", { ...body, fact_type: v.fact_type });
    },
    { success: fact ? "Fact saved. An edited fact needs your verification again." : "Fact added. Verify it before it can be used.", onDone: onClose },
  );
  const err = form.formState.errors;
  return (
    <form className="flex flex-col gap-4" onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate>
      {!fact ? (
        <Field label="Kind of fact">
          {(p) => (
            <Select {...p} {...form.register("fact_type")}>
              {FACT_TYPES.map((t) => (
                <option key={t} value={t}>
                  {humanize(t)}
                </option>
              ))}
            </Select>
          )}
        </Field>
      ) : null}
      <Field label="Title" error={err.title?.message}>
        {(p) => <Input {...p} data-testid="fact-title" {...form.register("title")} />}
      </Field>
      <Field label="Statement" hint="Only what is true and what you can stand behind in an interview. Numbers are used exactly as written here." error={err.statement?.message}>
        {(p) => <Textarea {...p} rows={4} data-testid="fact-statement" {...form.register("statement")} />}
      </Field>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Topic" optional>
          {(p) => <Input {...p} {...form.register("topic")} />}
        </Field>
        <Field label="From" optional>
          {(p) => <Input {...p} type="date" {...form.register("start_date")} />}
        </Field>
        <Field label="Until" optional>
          {(p) => <Input {...p} type="date" {...form.register("end_date")} />}
        </Field>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Expires on" optional hint="For certifications and clearances.">
          {(p) => <Input {...p} type="date" {...form.register("expires_on")} />}
        </Field>
        <Field label="Confidentiality" hint={CONFIDENTIALITY.find((c) => c.value === form.watch("confidentiality"))?.hint}>
          {(p) => (
            <Select {...p} {...form.register("confidentiality")}>
              {CONFIDENTIALITY.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      <Checkbox label="This is current" {...form.register("is_current")} />
      {fact ? (
        <Field label="Why you are changing it" optional hint="Kept in the fact's history.">
          {(p) => <Input {...p} {...form.register("reason")} />}
        </Field>
      ) : null}
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" busy={save.isPending} data-testid="fact-save">
          {fact ? "Save fact" : "Add fact"}
        </Button>
      </div>
    </form>
  );
}

function History({ factId }: { factId: string }) {
  const q = useGet<Rec[]>("/profile/facts/{fact_id}/history", { path: { fact_id: factId } });
  return (
    <QueryState query={q} what="The history" empty={<p className="text-sm text-ink-2">No earlier versions.</p>}>
      {(rows) => (
        <ol className="flex flex-col gap-3">
          {rows.map((r) => (
            <li key={r.id} className="border-l-2 border-rule pl-3 text-sm">
              <p className="font-semibold">
                Version {r.revision}, {fmtDateTime(r.created_at)}
              </p>
              {r.reason ? <p className="text-ink-2">Reason: {r.reason}</p> : null}
              <p className="mt-1 break-words">{(r.snapshot as Rec | undefined)?.statement ?? ""}</p>
              {(r.snapshot as Rec | undefined)?.status ? <Status value={r.snapshot.status} label={STATUS_LABEL[r.snapshot.status]} /> : null}
            </li>
          ))}
        </ol>
      )}
    </QueryState>
  );
}

export function FactsTab() {
  const [status, setStatus] = useState("");
  const [type, setType] = useState("");
  const [editing, setEditing] = useState<Rec | "new" | null>(null);
  const [historyOf, setHistoryOf] = useState<Rec | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [disclose, setDisclose] = useState(false);
  const q = useGet<Rec[]>("/profile/facts", { query: { status: status || undefined, fact_type: type || undefined } });
  const verify = useAct((ids: string[]) => api.post("/profile/facts/verify", { fact_ids: ids, disclosure_approved: disclose ? true : null }), {
    success: (_r, ids) => `${plural(ids.length, "fact")} verified.`,
    onDone: () => setSelected(new Set()),
  });
  const act = useAct((a: { id: string; action: "reject" | "restore" | "approve_disclosure" | "revoke_disclosure" }) => api.post("/profile/facts/{fact_id}/{action}", undefined, { path: { fact_id: a.id, action: a.action } }));

  const columns = useMemo<Column<Rec>[]>(
    () => [
      {
        key: "pick",
        header: "Select",
        cell: (f) =>
          f.status === "unverified" ? (
            <input
              type="checkbox"
              className="h-4 w-4 accent-(--airway)"
              aria-label={`Select: ${f.title}`}
              checked={selected.has(f.id)}
              onChange={(e) =>
                setSelected((s) => {
                  const n = new Set(s);
                  if (e.target.checked) n.add(f.id);
                  else n.delete(f.id);
                  return n;
                })
              }
            />
          ) : null,
      },
      {
        key: "statement",
        header: "Fact",
        value: (f) => `${f.title} ${f.statement} ${f.topic ?? ""}`,
        className: "min-w-72",
        cell: (f) => (
          <div>
            <p className="font-semibold">{f.title}</p>
            {f.statement !== f.title ? <p className="text-ink-2">{f.statement}</p> : null}
            <details className="mt-1 text-xs text-ink-2">
              <summary className="cursor-pointer text-airway">Source</summary>
              <p className="mt-1">
                {f.source_filename ? `${f.source_filename}${f.source_page ? `, page ${f.source_page}` : ""}` : `Entered ${f.origin === "manual" ? "by you" : `through ${humanize(f.origin)}`}`}
                {f.confidence !== null && f.confidence !== undefined ? `, extraction confidence ${fmtPct(f.confidence)}` : ""}
              </p>
              {f.source_excerpt ? <blockquote className="mt-1 border-l-2 border-rule pl-2 italic">{f.source_excerpt}</blockquote> : null}
              {f.start_date || f.end_date ? <p className="mt-1">{fmtDate(f.start_date, "?")} to {f.is_current ? "now" : fmtDate(f.end_date, "?")}</p> : null}
              {f.expires_on ? <p className="mt-1">Expires {fmtDate(f.expires_on)}</p> : null}
            </details>
          </div>
        ),
      },
      { key: "type", header: "Kind", value: (f) => humanize(f.fact_type), cell: (f) => humanize(f.fact_type), wide: true },
      {
        key: "status",
        header: "Status",
        value: (f) => f.status,
        cell: (f) => (
          <div className="flex flex-col items-start gap-1">
            <Status value={f.status} label={STATUS_LABEL[f.status]} />
            {f.status === "verified" ? <Badge tone={f.publishable ? "terrain" : "neutral"}>{f.publishable ? "May appear in documents" : f.disclosure_approved ? "Kept out: confidential" : "Not approved for documents"}</Badge> : null}
          </div>
        ),
      },
      { key: "conf", header: "Confidentiality", value: (f) => f.confidentiality, cell: (f) => humanize(f.confidentiality), wide: true },
      {
        key: "actions",
        header: "Actions",
        cell: (f) => (
          <div className="flex flex-wrap gap-1">
            {f.status === "unverified" ? (
              <Button size="sm" variant="primary" onClick={() => verify.mutate([f.id])} data-testid="fact-verify">
                Verify
              </Button>
            ) : null}
            {f.status === "verified" ? (
              <Button size="sm" onClick={() => act.mutate({ id: f.id, action: f.disclosure_approved ? "revoke_disclosure" : "approve_disclosure" })}>
                {f.disclosure_approved ? "Keep out of documents" : "Allow in documents"}
              </Button>
            ) : null}
            {f.status === "rejected" ? (
              <Button size="sm" onClick={() => act.mutate({ id: f.id, action: "restore" })}>
                Restore
              </Button>
            ) : (
              <Button size="sm" variant="ghost" onClick={() => act.mutate({ id: f.id, action: "reject" })}>
                Reject
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => setEditing(f)}>
              Edit
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setHistoryOf(f)}>
              History
            </Button>
          </div>
        ),
      },
    ],
    [selected, verify, act],
  );

  return (
    <>
      <QueryState query={q} what="Your facts">
        {(rows) => (
          <DataTable
            testId="facts"
            rows={rows}
            columns={columns}
            rowKey={(f) => f.id}
            caption="Career facts with their source and verification status"
            searchLabel="Search facts"
            emptyTitle="No facts yet"
            emptyHint="Upload a resume or certificate under Documents, or add a fact yourself. Nothing is used until you verify it."
            filters={
              <>
                <FilterSelect label="Status" value={status} onChange={setStatus} testId="facts-status" options={FACT_STATUSES.map((s) => ({ value: s, label: STATUS_LABEL[s] }))} />
                <FilterSelect label="Kind" value={type} onChange={setType} testId="facts-type" options={FACT_TYPES.map((t) => ({ value: t, label: humanize(t) }))} />
              </>
            }
            toolbar={
              <>
                {selected.size > 0 ? (
                  <>
                    <Checkbox label="Also allow them in documents" checked={disclose} onChange={(e) => setDisclose(e.target.checked)} />
                    <Button variant="primary" size="sm" busy={verify.isPending} onClick={() => verify.mutate([...selected])}>
                      Verify {plural(selected.size, "selected fact")}
                    </Button>
                  </>
                ) : null}
                <Button size="sm" onClick={() => setEditing("new")} data-testid="fact-add">
                  Add a fact
                </Button>
              </>
            }
          />
        )}
      </QueryState>
      <Dialog open={editing !== null} onOpenChange={(o) => !o && setEditing(null)} title={editing === "new" ? "Add a fact" : "Edit fact"} description="Facts are the only source of personal claims in resumes, letters and interview answers.">
        {editing !== null ? <FactForm fact={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
      </Dialog>
      <Dialog open={historyOf !== null} onOpenChange={(o) => !o && setHistoryOf(null)} title="Fact history" description={historyOf?.title}>
        {historyOf ? <History factId={historyOf.id} /> : null}
      </Dialog>
    </>
  );
}
