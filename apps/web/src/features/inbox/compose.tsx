"use client";

import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/feedback";
import { Field, Input, Select, Textarea } from "@/components/ui/form";
import { humanize, splitList, type Rec } from "@/lib/utils";

const EXTRA: Record<string, Array<{ key: string; label: string; hint?: string; list?: boolean }>> = {
  availability: [{ key: "availability", label: "Times you are available", hint: "One per line.", list: true }],
  reschedule: [{ key: "availability", label: "Other times you can offer", hint: "One per line.", list: true }],
  confirmation: [
    { key: "interview_round", label: "Round" },
    { key: "interview_when", label: "Date and time as it should read" },
  ],
  thank_you: [{ key: "interview_round", label: "Round" }],
  document_response: [{ key: "documents", label: "Documents you are sending", hint: "One per line.", list: true }],
  referral: [{ key: "referrer_name", label: "Who referred you" }],
  salary_discussion: [{ key: "amount_text", label: "Amount as it should read", hint: "Only an amount you decide yourself. Nothing is suggested or invented." }],
  offer_clarification: [{ key: "questions", label: "Your questions", hint: "One per line.", list: true }],
  joining_date: [{ key: "joining_on", label: "Joining date as it should read" }],
};

/** Starts a draft from a template. The draft is never sent from here: sending needs an approval for the exact text. */
export function Compose({ onCreated }: { onCreated: () => void }) {
  const kinds = useGet<string[]>("/mail/kinds");
  const apps = useGet<Rec[]>("/applications");
  const [kind, setKind] = useState("follow_up");
  const [appId, setAppId] = useState("");
  const [to, setTo] = useState("");
  const [cc, setCc] = useState("");
  const [recipient, setRecipient] = useState("");
  const [note, setNote] = useState("");
  const [extra, setExtra] = useState<Record<string, string>>({});
  const create = useAct(
    () => {
      const body: Rec = { kind, application_id: appId || null, to: splitList(to), cc: splitList(cc), recipient_name: recipient || null, note: note || null };
      for (const f of EXTRA[kind] ?? []) {
        const v = (extra[f.key] ?? "").trim();
        if (v) body[f.key] = f.list ? v.split("\n").map((x) => x.trim()).filter(Boolean) : v;
      }
      return api.post<Rec>("/mail/drafts", body);
    },
    { success: "Draft written. Read it, then request approval to send.", onDone: onCreated },
  );
  return (
    <form
      className="grid max-w-3xl gap-4 md:grid-cols-2"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
      data-testid="compose-form"
    >
      <Notice className="md:col-span-2" title="Writing a draft sends nothing">
        The text is built from a template and your verified facts. You then approve the exact recipient and text before it can go out.
      </Notice>
      <Field label="Kind of message">
        {(p) => (
          <Select {...p} value={kind} onChange={(e) => setKind(e.target.value)} data-testid="compose-kind">
            {(kinds.data ?? ["follow_up"]).map((k) => (
              <option key={k} value={k}>
                {humanize(k)}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="About application" optional>
        {(p) => (
          <Select {...p} value={appId} onChange={(e) => setAppId(e.target.value)} data-testid="compose-application">
            <option value="">None</option>
            {(apps.data ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.title}, {a.employer}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="To" hint="Up to five addresses, separated by commas. Addresses on your do-not-contact list are refused.">
        {(p) => <Input {...p} value={to} onChange={(e) => setTo(e.target.value)} required autoComplete="off" data-testid="compose-to" />}
      </Field>
      <Field label="Copy to" optional>
        {(p) => <Input {...p} value={cc} onChange={(e) => setCc(e.target.value)} autoComplete="off" />}
      </Field>
      <Field label="Name to greet" optional>
        {(p) => <Input {...p} value={recipient} onChange={(e) => setRecipient(e.target.value)} maxLength={120} />}
      </Field>
      {(EXTRA[kind] ?? []).map((f) => (
        <Field key={f.key} label={f.label} hint={f.hint} optional>
          {(p) =>
            f.list ? (
              <Textarea {...p} rows={3} value={extra[f.key] ?? ""} onChange={(e) => setExtra({ ...extra, [f.key]: e.target.value })} />
            ) : (
              <Input {...p} value={extra[f.key] ?? ""} onChange={(e) => setExtra({ ...extra, [f.key]: e.target.value })} />
            )
          }
        </Field>
      ))}
      <Field label="Anything to add" optional className="md:col-span-2">
        {(p) => <Textarea {...p} rows={3} value={note} onChange={(e) => setNote(e.target.value)} />}
      </Field>
      <div className="flex justify-end md:col-span-2">
        <Button type="submit" variant="primary" busy={create.isPending} data-testid="compose-create">
          Write draft
        </Button>
      </div>
    </form>
  );
}
