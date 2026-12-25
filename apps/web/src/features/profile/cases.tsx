"use client";

import { useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, EmptyState, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select, Textarea } from "@/components/ui/form";
import { Strip, Toolbar } from "@/components/ui/layout";
import { humanize, splitList, type Rec } from "@/lib/utils";
import { CONFIDENTIALITY } from "./facts";

const PARTS: Array<[string, string]> = [
  ["problem", "Problem"],
  ["constraints", "Constraints"],
  ["architecture", "Architecture"],
  ["role", "Your role"],
  ["investigation", "Investigation"],
  ["root_cause", "Root cause"],
  ["technical_actions", "Technical actions"],
  ["managerial_actions", "Managerial actions"],
  ["resolution", "Resolution"],
  ["impact", "Impact"],
  ["lessons", "Lessons"],
];

const schema = z.object({
  title: z.string().trim().min(1, "Name the case.").max(300),
  industry: z.string().optional(),
  problem: z.string(), constraints: z.string(), architecture: z.string(), role: z.string(), investigation: z.string(), root_cause: z.string(),
  technical_actions: z.string(), managerial_actions: z.string(), resolution: z.string(), impact: z.string(), lessons: z.string(),
  tags: z.string(),
  customer_name: z.string().optional(),
  customer_identity_cleared: z.boolean(),
  internal_terms: z.string(),
  confidentiality: z.string(),
});
type Values = z.infer<typeof schema>;

function CaseForm({ item, onClose }: { item: Rec | null; onClose: () => void }) {
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: {
      title: item?.title ?? "", industry: item?.industry ?? "",
      problem: item?.problem ?? "", constraints: item?.constraints ?? "", architecture: item?.architecture ?? "", role: item?.role ?? "",
      investigation: item?.investigation ?? "", root_cause: item?.root_cause ?? "", technical_actions: item?.technical_actions ?? "",
      managerial_actions: item?.managerial_actions ?? "", resolution: item?.resolution ?? "", impact: item?.impact ?? "", lessons: item?.lessons ?? "",
      tags: (item?.tags ?? []).join(", "), customer_name: item?.customer_name ?? "", customer_identity_cleared: item?.customer_identity_cleared ?? false,
      internal_terms: (item?.internal_terms ?? []).join(", "), confidentiality: item?.confidentiality ?? "restricted",
    },
  });
  const save = useAct(
    (v: Values) => {
      const body = { ...v, industry: v.industry || null, customer_name: v.customer_name || null, tags: splitList(v.tags), internal_terms: splitList(v.internal_terms), evidence_fact_ids: item?.evidence_fact_ids ?? [] };
      return item ? api.put("/profile/cases/{case_id}", body, { path: { case_id: item.id } }) : api.post("/profile/cases", body);
    },
    { success: "Case saved as a draft. Verify it before it is used in answers.", onDone: onClose },
  );
  return (
    <form className="flex flex-col gap-4" onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate>
      <div className="grid gap-4 sm:grid-cols-[2fr_1fr]">
        <Field label="Title" error={form.formState.errors.title?.message}>
          {(p) => <Input {...p} data-testid="case-title" {...form.register("title")} />}
        </Field>
        <Field label="Industry" optional>
          {(p) => <Input {...p} {...form.register("industry")} />}
        </Field>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        {PARTS.map(([key, label]) => (
          <Field key={key} label={label}>
            {(p) => <Textarea {...p} rows={2} {...form.register(key as keyof Values)} />}
          </Field>
        ))}
        <Field label="Tags" hint="Separate with commas.">
          {(p) => <Input {...p} {...form.register("tags")} />}
        </Field>
      </div>
      <fieldset className="rounded-md border border-rule p-3">
        <legend className="px-1 text-sm font-semibold">What may be disclosed</legend>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Customer name" optional hint="Replaced by a neutral description unless you tick the box below.">
            {(p) => <Input {...p} {...form.register("customer_name")} />}
          </Field>
          <Field label="Internal terms to keep out" hint="Project code names and system names. Separate with commas.">
            {(p) => <Input {...p} {...form.register("internal_terms")} />}
          </Field>
          <Checkbox label="I am allowed to name this customer" hint="Leave unticked when in doubt." {...form.register("customer_identity_cleared")} />
          <Field label="Confidentiality">
            {(p) => (
              <Select {...p} {...form.register("confidentiality")}>
                {CONFIDENTIALITY.map((c) => (
                  <option key={c.value} value={c.value}>
                    {c.label}: {c.hint}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </div>
      </fieldset>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" busy={save.isPending} data-testid="case-save">
          Save case
        </Button>
      </div>
    </form>
  );
}

export function CasesTab() {
  const q = useGet<Rec[]>("/profile/cases");
  const [editing, setEditing] = useState<Rec | "new" | null>(null);
  const setStatus = useAct((a: { id: string; status: "verified" | "draft" | "rejected" }) => api.post("/profile/cases/{case_id}/{status}", undefined, { path: { case_id: a.id, status: a.status } }), {
    success: (_r, a) => (a.status === "verified" ? "Case verified. It can now be used in interview answers." : `Case marked as ${a.status}.`),
  });
  const remove = useAct((id: string) => api.del("/profile/cases/{case_id}", { path: { case_id: id } }), { success: "Case deleted." });
  return (
    <>
      <Toolbar>
        <p className="prose-measure flex-1 text-sm text-ink-2">Real situations you handled, written once and reused for STAR and practical-case answers. Only verified cases are used, and customer names stay out unless you cleared them.</p>
        <Button variant="primary" onClick={() => setEditing("new")} data-testid="case-add">
          Add a case
        </Button>
      </Toolbar>
      <QueryState query={q} what="Your cases" empty={<EmptyState title="No cases yet">Write up two or three incidents, migrations or turnarounds you led. They make interview answers specific.</EmptyState>}>
        {(rows) => (
          <ul className="flex flex-col gap-3" data-testid="cases">
            {rows.map((c) => (
              <Strip as="li" key={c.id} tone={c.status === "verified" ? "terrain" : c.status === "rejected" ? "alert" : "caution"}>
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="font-semibold">{c.title}</p>
                    <p className="text-sm text-ink-2">{[c.industry, c.role].filter(Boolean).join(", ")}</p>
                  </div>
                  <span className="flex flex-wrap gap-2">
                    <Status value={c.status} label={c.status === "draft" ? "Draft, not used yet" : undefined} />
                    <Badge>{humanize(c.confidentiality)}</Badge>
                    <Badge tone={c.customer_identity_cleared ? "terrain" : "neutral"}>{c.customer_identity_cleared ? "Customer may be named" : "Customer name withheld"}</Badge>
                  </span>
                </div>
                {c.impact ? <p className="mt-2 text-sm">Impact: {c.impact}</p> : null}
                {(c.tags as string[]).length ? <p className="mt-1 text-xs text-ink-2">Tags: {(c.tags as string[]).join(", ")}</p> : null}
                <div className="mt-3 flex flex-wrap gap-2">
                  {c.status !== "verified" ? (
                    <Button size="sm" variant="primary" busy={setStatus.isPending && setStatus.variables?.id === c.id} onClick={() => setStatus.mutate({ id: c.id, status: "verified" })} data-testid="case-verify">
                      Verify
                    </Button>
                  ) : (
                    <Button size="sm" onClick={() => setStatus.mutate({ id: c.id, status: "draft" })}>
                      Back to draft
                    </Button>
                  )}
                  <Button size="sm" onClick={() => setEditing(c)}>
                    Edit
                  </Button>
                  <ConfirmButton label="Delete" confirmLabel="Delete case" explain="This case is removed from your library." onConfirm={() => remove.mutate(c.id)} busy={remove.isPending} />
                </div>
              </Strip>
            ))}
          </ul>
        )}
      </QueryState>
      <Dialog wide open={editing !== null} onOpenChange={(o) => !o && setEditing(null)} title={editing === "new" ? "Add a case" : "Edit case"} description="Write it the way you would tell it. Leave out anything you could not defend in the room.">
        {editing !== null ? <CaseForm item={editing === "new" ? null : editing} onClose={() => setEditing(null)} /> : null}
      </Dialog>
    </>
  );
}
