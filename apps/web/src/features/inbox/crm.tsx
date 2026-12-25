"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Textarea } from "@/components/ui/form";
import { Section } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDateTime, humanize, splitList, type Rec } from "@/lib/utils";

function RecruiterDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const blank = { email: "", name: "", title: "", phone: "", employer_name: "", notes: "", authorized: false };
  const [f, setF] = useState(blank);
  const save = useAct(() => api.put("/recruiters", { ...f, phone: f.phone || null, title: f.title || null, employer_name: f.employer_name || null }), {
    success: "Contact saved.",
    onDone: () => {
      setF(blank);
      onOpenChange(false);
    },
  });
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Add a recruiting contact"
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} onClick={() => save.mutate()} disabled={!f.email} data-testid="recruiter-save">
            Save contact
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Email">{(p) => <Input {...p} type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} autoComplete="off" data-testid="recruiter-email" />}</Field>
        <Field label="Name" optional>{(p) => <Input {...p} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} data-testid="recruiter-name" />}</Field>
        <Field label="Role" optional>{(p) => <Input {...p} value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />}</Field>
        <Field label="Phone" optional>{(p) => <Input {...p} value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} />}</Field>
        <Field label="Employer" optional className="sm:col-span-2">{(p) => <Input {...p} value={f.employer_name} onChange={(e) => setF({ ...f, employer_name: e.target.value })} />}</Field>
        <Field label="Notes" optional className="sm:col-span-2">{(p) => <Textarea {...p} rows={2} value={f.notes} onChange={(e) => setF({ ...f, notes: e.target.value })} />}</Field>
        <Checkbox
          className="sm:col-span-2"
          label="I confirm this is a recruiting contact I may write to"
          hint="Only you can confirm this. Automation never writes to a contact you have not confirmed."
          checked={f.authorized}
          onChange={(e) => setF({ ...f, authorized: e.target.checked })}
        />
      </div>
    </Dialog>
  );
}

export function Recruiters() {
  const q = useGet<Rec[]>("/recruiters");
  const [open, setOpen] = useState(false);
  const flags = useAct((a: { id: string; body: Rec }) => api.patch("/recruiters/{recruiter_id}", a.body, { path: { recruiter_id: a.id } }), { success: "Updated." });
  const remove = useAct((id: string) => api.del("/recruiters/{recruiter_id}", { path: { recruiter_id: id } }), { success: "Contact removed." });
  return (
    <>
      <QueryState query={q} what="Recruiting contacts">
        {(rows) => (
          <DataTable
            testId="recruiters"
            rows={rows}
            rowKey={(r) => r.id}
            caption="Recruiting contacts"
            searchLabel="Search contacts"
            emptyTitle="No recruiting contact yet"
            emptyHint="Add the people you are in touch with. Contacts are also added from mail you receive."
            toolbar={
              <Button variant="primary" onClick={() => setOpen(true)} data-testid="recruiter-add">
                Add a contact
              </Button>
            }
            columns={[
              { key: "name", header: "Name", value: (r) => r.name || r.email, cell: (r) => <span className="font-semibold">{r.name || "No name"}</span> },
              { key: "email", header: "Email", value: (r) => r.email, cell: (r) => <span className="break-all">{r.email}</span> },
              { key: "employer", header: "Employer", value: (r) => r.employer, cell: (r) => r.employer ?? "Not set", wide: true },
              { key: "source", header: "Added from", value: (r) => r.source, cell: (r) => humanize(r.source), wide: true },
              {
                key: "state",
                header: "May be written to",
                value: (r) => (r.opted_out ? "opted out" : r.authorized ? "confirmed" : "not confirmed"),
                cell: (r) => (r.opted_out ? <Badge tone="alert">Asked not to be contacted</Badge> : r.authorized ? <Badge tone="terrain">Confirmed by you</Badge> : <Badge tone="caution">Not confirmed</Badge>),
              },
              {
                key: "actions",
                header: "Actions",
                cell: (r) => (
                  <span className="flex flex-wrap gap-2">
                    <Button size="sm" onClick={() => flags.mutate({ id: r.id, body: { authorized: !r.authorized } })} busy={flags.isPending && flags.variables?.id === r.id}>
                      {r.authorized ? "Withdraw confirmation" : "Confirm"}
                    </Button>
                    <Button size="sm" onClick={() => flags.mutate({ id: r.id, body: { opted_out: !r.opted_out } })}>
                      {r.opted_out ? "Allow contact again" : "Mark as opted out"}
                    </Button>
                    <ConfirmButton label="Remove" confirmLabel="Remove contact" explain="The contact is deleted. Messages already exchanged are kept." onConfirm={() => remove.mutate(r.id)} busy={remove.isPending} />
                  </span>
                ),
              },
            ]}
          />
        )}
      </QueryState>
      <RecruiterDialog open={open} onOpenChange={setOpen} />
    </>
  );
}

function EmployerDialog({ employer, onClose }: { employer: Rec; onClose: () => void }) {
  const [industry, setIndustry] = useState<string>(employer.industry ?? "");
  const [website, setWebsite] = useState<string>(employer.website ?? "");
  const [domains, setDomains] = useState<string>(((employer.domains ?? []) as string[]).join(", "));
  const [technology, setTechnology] = useState<string>(((employer.research?.technology ?? []) as string[]).join(", "));
  const [notes, setNotes] = useState<string>(employer.research?.notes ?? "");
  const save = useAct(
    () => api.patch("/employers/{employer_id}", { industry: industry || null, website: website || null, domains: splitList(domains), technology: splitList(technology), notes }, { path: { employer_id: employer.id } }),
    { success: "Employer saved.", onDone: onClose },
  );
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={employer.name}
      description="What you know about this employer. Used for interview preparation; nothing here is looked up or guessed."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" busy={save.isPending} onClick={() => save.mutate()} data-testid="employer-save">
            Save employer
          </Button>
        </>
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Industry" optional>{(p) => <Input {...p} value={industry} onChange={(e) => setIndustry(e.target.value)} data-testid="employer-industry" />}</Field>
        <Field label="Website" optional>{(p) => <Input {...p} type="url" value={website} onChange={(e) => setWebsite(e.target.value)} />}</Field>
        <Field label="Mail domains" optional hint="Used to link replies to this employer." className="sm:col-span-2">{(p) => <Input {...p} value={domains} onChange={(e) => setDomains(e.target.value)} />}</Field>
        <Field label="Technology they use" optional hint="Separate with commas." className="sm:col-span-2">{(p) => <Input {...p} value={technology} onChange={(e) => setTechnology(e.target.value)} />}</Field>
        <Field label="Notes" optional className="sm:col-span-2">{(p) => <Textarea {...p} rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} />}</Field>
      </div>
    </Dialog>
  );
}

export function Employers() {
  const q = useGet<Rec[]>("/employers");
  const [editing, setEditing] = useState<Rec | null>(null);
  const exclude = useAct((a: { id: string; excluded: boolean }) => api.patch("/employers/{employer_id}", { excluded: a.excluded }, { path: { employer_id: a.id } }), {
    success: (_r, a) => (a.excluded ? "Excluded. No application or message is prepared for this employer." : "No longer excluded."),
  });
  return (
    <>
      <QueryState query={q} what="Employers">
        {(rows) => (
          <DataTable
            testId="employers"
            rows={rows}
            rowKey={(r) => r.id}
            caption="Employers"
            searchLabel="Search employers"
            emptyTitle="No employer yet"
            emptyHint="Employers are added when you import postings."
            columns={[
              { key: "name", header: "Employer", value: (r) => r.name, cell: (r) => <span className="font-semibold">{r.name}</span> },
              { key: "industry", header: "Industry", value: (r) => r.industry, cell: (r) => r.industry ?? "Not set", wide: true },
              { key: "domains", header: "Mail domains", value: (r) => ((r.domains ?? []) as string[]).join(" "), cell: (r) => ((r.domains ?? []) as string[]).join(", ") || "None", wide: true },
              { key: "excluded", header: "Status", value: (r) => (r.excluded ? "excluded" : "open"), cell: (r) => (r.excluded ? <Badge tone="alert">Excluded by you</Badge> : <Badge>Open</Badge>) },
              {
                key: "actions",
                header: "Actions",
                cell: (r) => (
                  <span className="flex flex-wrap gap-2">
                    <Button size="sm" onClick={() => setEditing(r)} data-testid="employer-edit">
                      Edit
                    </Button>
                    <Button size="sm" onClick={() => exclude.mutate({ id: r.id, excluded: !r.excluded })} busy={exclude.isPending && exclude.variables?.id === r.id} data-testid="employer-exclude">
                      {r.excluded ? "Stop excluding" : "Exclude"}
                    </Button>
                  </span>
                ),
              },
            ]}
          />
        )}
      </QueryState>
      {editing ? <EmployerDialog employer={editing} onClose={() => setEditing(null)} /> : null}
    </>
  );
}

export function Suppressions() {
  const q = useGet<Rec[]>("/suppressions");
  const [email, setEmail] = useState("");
  const add = useAct(() => api.post("/suppressions", { email }), { success: "Added. Nothing is sent to this address.", onDone: () => setEmail("") });
  const remove = useAct((id: string) => api.del("/suppressions/{suppression_id}", { path: { suppression_id: id } }), { success: "Removed from the list." });
  return (
    <Section title="Do not contact" lead="Addresses that asked not to be contacted, or that you added. Sending to them is refused, including by automation.">
      <form
        className="mb-4 flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          add.mutate();
        }}
      >
        <Field label="Email address" className="min-w-64 flex-1 sm:max-w-sm">
          {(p) => <Input {...p} type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="off" data-testid="suppression-email" />}
        </Field>
        <Button type="submit" busy={add.isPending} data-testid="suppression-add">
          Add to the list
        </Button>
      </form>
      <QueryState query={q} what="The do-not-contact list" empty={<p className="text-sm text-ink-2">The list is empty.</p>}>
        {(rows) => (
          <ul className="flex flex-col divide-y divide-rule rounded-md border border-rule bg-surface" data-testid="suppressions">
            {rows.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                <span className="break-all">
                  <span className="font-semibold">{s.email}</span> <span className="text-ink-2">({humanize(s.reason ?? "manual").toLowerCase()}, {fmtDateTime(s.created_at)})</span>
                </span>
                <ConfirmButton label="Remove" confirmLabel="Allow contact again" explain="Messages to this address become possible again." onConfirm={() => remove.mutate(s.id)} busy={remove.isPending} />
              </li>
            ))}
          </ul>
        )}
      </QueryState>
    </Section>
  );
}

export function FollowUps() {
  const q = useGet<Rec[]>("/followups");
  const apps = useGet<Rec[]>("/applications");
  const name = (id: string) => {
    const a = (apps.data ?? []).find((x) => x.id === id);
    return a ? `${a.title}, ${a.employer}` : "Application";
  };
  const run = useAct(() => api.post<Rec[]>("/followups/process-due"), {
    success: (r) => {
      const held = r.find((x) => x.state === "held");
      if (held) return `Nothing was prepared: ${held.reason}.`;
      return r.length ? `${r.length} follow-up(s) handled. Drafts wait for your approval.` : "No follow-up is due.";
    },
  });
  return (
    <Section
      title="Follow-ups"
      lead="A follow-up becomes a draft on its due date and waits for your approval. It is cancelled when a reply, an interview, a rejection or an opt-out arrives."
      actions={
        <Button onClick={() => run.mutate()} busy={run.isPending} data-testid="followups-run">
          Prepare the ones that are due
        </Button>
      }
    >
      <QueryState query={q} what="Follow-ups" empty={<p className="text-sm text-ink-2">No follow-up is scheduled. Schedule them from a submitted application.</p>}>
        {(rows) => (
          <DataTable
            testId="followups"
            rows={rows}
            rowKey={(r) => r.id}
            caption="Follow-ups"
            searchable={false}
            emptyTitle="No follow-up"
            columns={[
              { key: "app", header: "Application", value: (r) => name(r.application_id), cell: (r) => <Link href={`/applications/${r.application_id}`}>{name(r.application_id)}</Link> },
              { key: "n", header: "Number", value: (r) => r.sequence_no, cell: (r) => r.sequence_no, align: "right" },
              { key: "due", header: "Due", value: (r) => r.due_at, cell: (r) => fmtDateTime(r.due_at) },
              { key: "status", header: "Status", value: (r) => r.status, cell: (r) => <Status value={r.status} /> },
              { key: "why", header: "Reason", value: (r) => r.cancel_reason, cell: (r) => (r.cancel_reason ? humanize(r.cancel_reason) : ""), wide: true },
            ]}
          />
        )}
      </QueryState>
    </Section>
  );
}
