"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { Badge, EmptyState, Evidence, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Field, FilterSelect, Input, Select, Textarea } from "@/components/ui/form";
import { Strip } from "@/components/ui/layout";
import { ApprovalCard } from "@/features/approvals/summary";
import { cn, fmtDateTime, fmtPct, humanize, relTime, toneFor, type Rec } from "@/lib/utils";

function DraftEditor({ msg, onDone }: { msg: Rec; onDone: () => void }) {
  const [subject, setSubject] = useState<string>(msg.subject ?? "");
  const [body, setBody] = useState<string>(msg.body ?? "");
  const save = useAct(() => api.patch("/mail/messages/{message_id}", { subject, body }, { path: { message_id: msg.id } }), {
    success: "Draft saved. An approval asked for the earlier text no longer applies.",
    onDone,
  });
  return (
    <form
      className="mt-3 flex flex-col gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <Field label="Subject">{(p) => <Input {...p} value={subject} onChange={(e) => setSubject(e.target.value)} maxLength={500} data-testid="draft-subject" />}</Field>
      <Field label="Message">{(p) => <Textarea {...p} rows={10} value={body} onChange={(e) => setBody(e.target.value)} data-testid="draft-body" />}</Field>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" busy={save.isPending} data-testid="draft-save">
          Save draft
        </Button>
      </div>
    </form>
  );
}

function Message({ id, brief }: { id: string; brief: Rec }) {
  const outbound = brief.direction !== "in" && brief.direction !== "inbound";
  // Outbound messages carry approvals and problems, which only the single-message endpoint returns.
  const detail = useGet<Rec>("/mail/messages/{message_id}", { path: { message_id: id } }, { enabled: outbound });
  const m = { ...brief, ...(detail.data ?? {}) } as Rec;
  const [editing, setEditing] = useState(false);
  const path = { path: { message_id: id } };
  const askApproval = useAct(() => api.post("/mail/messages/{message_id}/approval", { ttl_hours: 72 }, path), { success: "Approval requested. Check the exact recipient and text below." });
  const send = useAct(() => api.post<Rec>("/mail/messages/{message_id}/send", undefined, path), { success: (r) => `Message ${humanize(String(r.state ?? "sent")).toLowerCase()}.` });
  const discard = useAct(() => api.del("/mail/messages/{message_id}", path), { success: "Draft discarded." });
  const reconcile = useAct(() => api.post("/mail/messages/{message_id}/reconcile", undefined, path), { success: "Checked with the mailbox." });
  const resolve = useAct((sent: boolean) => api.post("/mail/messages/{message_id}/resolve", { sent }, path), { success: "Recorded." });
  const approvals = (m.approvals ?? []) as Rec[];
  const problems = (m.problems ?? []) as unknown[];
  const flags = (m.injection_flags ?? []) as unknown[];
  const evidence = (m.classification_evidence ?? []) as unknown[];
  return (
    <Strip as="li" tone={m.status === "pending_approval" ? "clearance" : outbound ? toneFor(m.status) : "neutral"} data-testid="message">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm">
          <span className="font-semibold">{outbound ? "From you" : `From ${m.from}`}</span> to {((m.to ?? []) as string[]).join(", ") || "nobody yet"}
          {((m.cc ?? []) as string[]).length ? `, copy to ${(m.cc as string[]).join(", ")}` : ""}
        </p>
        <span className="flex flex-wrap items-center gap-2 text-xs text-ink-2">
          {outbound ? <Badge>{humanize(m.kind)}</Badge> : null}
          <Status value={m.status} />
          {m.evidence_label ? <Evidence label={m.evidence_label} /> : null}
          {fmtDateTime(m.sent_at ?? m.received_at ?? m.created_at)}
        </span>
      </div>
      <p className="mt-1 font-semibold break-words">{m.subject}</p>
      {!outbound && m.classification ? (
        <p className="mt-1 text-sm text-ink-2">
          Read as: <span className="font-semibold text-ink">{humanize(m.classification)}</span>
          {m.classification_confidence !== null && m.classification_confidence !== undefined ? ` (confidence ${fmtPct(m.classification_confidence, 0)})` : ""}
          {evidence.length ? `. Based on: ${evidence.map((x) => (typeof x === "string" ? x : ((x as Rec).text ?? JSON.stringify(x)))).join("; ")}` : ""}
        </p>
      ) : null}
      {flags.length ? (
        <Notice tone="caution" className="mt-2" title="This message contains text that reads like instructions">
          It is shown as text only. Nothing in a message can grant a permission, change your facts or start an action. Found: {flags.map((f) => (typeof f === "string" ? humanize(f) : JSON.stringify(f))).join(", ")}.
        </Notice>
      ) : null}
      {editing ? <DraftEditor msg={m} onDone={() => setEditing(false)} /> : <pre className="mt-2 max-h-96 overflow-auto rounded-sm bg-sunken/60 p-3 font-sans text-sm whitespace-pre-wrap">{m.body}</pre>}
      {((m.attachments ?? []) as Rec[]).length ? (
        <p className="mt-2 text-sm text-ink-2">Attached: {((m.attachments ?? []) as Rec[]).map((a) => a.filename ?? a.name ?? "file").join(", ")}</p>
      ) : null}
      {m.error ? <p className="mt-2 text-sm text-alert">Error: {m.error}</p> : null}
      {problems.length ? (
        <Notice tone="alert" className="mt-2" title="This draft cannot be sent yet">
          {problems.map((p) => (typeof p === "string" ? p : ((p as Rec).message ?? JSON.stringify(p)))).join("; ")}
        </Notice>
      ) : null}
      {outbound && !editing ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {m.status === "draft" ? (
            <>
              <Button variant="clearance" onClick={() => askApproval.mutate()} busy={askApproval.isPending} data-testid="mail-request-approval">
                Request approval to send
              </Button>
              <Button onClick={() => setEditing(true)} data-testid="draft-edit">
                Edit
              </Button>
            </>
          ) : null}
          {m.status === "approved" ? (
            <Button variant="primary" onClick={() => send.mutate()} busy={send.isPending} data-testid="mail-send">
              Send now
            </Button>
          ) : null}
          {m.status === "uncertain" ? (
            <>
              <Button onClick={() => reconcile.mutate()} busy={reconcile.isPending}>
                Check with the mailbox
              </Button>
              <Button onClick={() => resolve.mutate(true)} busy={resolve.isPending}>
                It was sent
              </Button>
              <Button onClick={() => resolve.mutate(false)} busy={resolve.isPending}>
                It was not sent
              </Button>
            </>
          ) : null}
          {m.status === "draft" || m.status === "pending_approval" || m.status === "approved" ? (
            <ConfirmButton label="Discard" confirmLabel="Discard draft" explain="The draft and any approval asked for it are cancelled." onConfirm={() => discard.mutate()} busy={discard.isPending} testId="draft-discard" />
          ) : null}
        </div>
      ) : null}
      {m.status === "uncertain" ? <p className="mt-2 text-sm text-caution">The mailbox did not confirm the send. It is not sent again until you settle what happened, so a duplicate cannot go out.</p> : null}
      {approvals.length ? (
        <ul className="mt-3 flex flex-col gap-3">
          {approvals.map((a) => (
            <li key={a.id} className="rounded-md border border-rule bg-surface p-3">
              <ApprovalCard approval={a} />
            </li>
          ))}
        </ul>
      ) : null}
    </Strip>
  );
}

function Thread({ id }: { id: string }) {
  const q = useGet<Rec>("/mail/threads/{thread_id}", { path: { thread_id: id } });
  const apps = useGet<Rec[]>("/applications");
  const [appId, setAppId] = useState("");
  const link = useAct(() => api.post("/mail/threads/{thread_id}/resolve", { application_id: appId || null }, { path: { thread_id: id } }), { success: "Conversation linked." });
  return (
    <QueryState query={q} what="This conversation">
      {(t) => (
        <div data-testid="thread">
          <h2 className="break-words">{t.subject}</h2>
          <p className="mb-3 text-sm text-ink-2">
            With {t.counterpart}.{" "}
            {t.application_id ? <Link href={`/applications/${t.application_id}`}>Open the application</Link> : "Not linked to an application."}
          </p>
          {t.match_status !== "matched" ? (
            <div className="mb-4 flex flex-wrap items-end gap-3 rounded-md border border-rule bg-surface p-3">
              <Field label={t.match_status === "ambiguous" ? "This could belong to more than one application. Which one?" : "Link to an application"} className="min-w-56 flex-1">
                {(p) => (
                  <Select {...p} value={appId} onChange={(e) => setAppId(e.target.value)}>
                    <option value="">None of them</option>
                    {(apps.data ?? []).map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.title}, {a.employer}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Button onClick={() => link.mutate()} busy={link.isPending}>
                Save link
              </Button>
            </div>
          ) : null}
          <ul className="flex flex-col gap-3">
            {((t.messages ?? []) as Rec[]).map((m) => (
              <Message key={m.id} id={m.id} brief={m} />
            ))}
          </ul>
        </div>
      )}
    </QueryState>
  );
}

export function Conversations() {
  const [box, setBox] = useState("all");
  const [q, setQ] = useState("");
  const [term, setTerm] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => {
    const t = setTimeout(() => setTerm(q.trim()), 250);
    return () => clearTimeout(t);
  }, [q]);
  const threads = useGet<Rec[]>("/mail/threads", { query: { box, q: term || undefined } });
  const sync = useAct(() => api.post<Rec>("/mail/sync"), {
    success: (r) => `Mailbox checked: ${r.fetched ?? r.received ?? r.new ?? 0} new message(s).`,
  });
  // a link from a notification or the assistant opens one conversation: /inbox?thread=<id>
  const [linked, setLinked] = useState<string | null>(null);
  useEffect(() => {
    const t = new URLSearchParams(window.location.search).get("thread");
    if (t && /^[0-9a-f-]{36}$/i.test(t)) {
      setLinked(t);
      setSelected(t);
    }
  }, []);
  useEffect(() => {
    if (threads.data && selected !== linked && !threads.data.some((t) => t.id === selected)) setSelected(threads.data[0]?.id ?? null);
    if (threads.data && selected === null) setSelected(threads.data[0]?.id ?? null);
  }, [threads.data, selected, linked]);
  return (
    <div className="grid gap-8 xl:grid-cols-[24rem_minmax(0,1fr)]">
      <div>
        <div className="mb-3 flex flex-wrap items-end gap-3">
          <Field label="Search conversations" className="min-w-40 flex-1">
            {(p) => <Input {...p} type="search" value={q} onChange={(e) => setQ(e.target.value)} className="h-9 text-sm" data-testid="threads-search" />}
          </Field>
          <FilterSelect
            label="Show"
            value={box}
            onChange={(v) => setBox(v || "all")}
            all={null}
            testId="threads-box"
            options={[
              { value: "all", label: "Everything" },
              { value: "inbox", label: "Received" },
              { value: "drafts", label: "Drafts" },
              { value: "sent", label: "Sent" },
            ]}
          />
          <Button onClick={() => sync.mutate()} busy={sync.isPending} data-testid="mail-sync">
            Check for new mail
          </Button>
        </div>
        <QueryState
          query={threads}
          what="Conversations"
          empty={<EmptyState title={term || box !== "all" ? "No conversation matches" : "No conversation yet"}>{term || box !== "all" ? "Change the search or what is shown." : "Replies appear here after you check for new mail. Drafts appear when you write one."}</EmptyState>}
        >
          {(rows) => (
            <ul className="flex flex-col gap-2" data-testid="threads-list">
              {rows.map((t) => (
                <Strip as="li" key={t.id} tone={t.id === selected ? "airway" : t.counts?.drafts ? "clearance" : "neutral"} className={cn(t.id === selected && "border-airway")}>
                  <button type="button" className="w-full text-left" onClick={() => setSelected(t.id)} aria-current={t.id === selected ? "true" : undefined} data-testid="thread-row">
                    <span className="block font-semibold break-words text-airway">{t.subject}</span>
                    <span className="block text-sm break-all text-ink-2">{t.counterpart}</span>
                    <span className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-2">
                      {t.classification ? <Badge tone={toneFor(t.classification)}>{humanize(t.classification)}</Badge> : null}
                      {t.match_status !== "matched" ? <Badge tone="caution">{t.match_status === "ambiguous" ? "Needs linking" : "Not linked"}</Badge> : null}
                      {t.counts.inbound} received, {t.counts.drafts} draft{t.counts.drafts === 1 ? "" : "s"}, {t.counts.sent} sent{t.last_message_at ? `, ${relTime(t.last_message_at)}` : ""}
                    </span>
                  </button>
                </Strip>
              ))}
            </ul>
          )}
        </QueryState>
      </div>
      <div className="min-w-0">{selected ? <Thread id={selected} /> : null}</div>
    </div>
  );
}
