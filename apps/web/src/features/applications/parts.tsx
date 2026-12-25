"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useDownload, useGet } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Badge, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select, Textarea } from "@/components/ui/form";
import { Strip } from "@/components/ui/layout";
import { fmtDateTime, humanize, relTime, toneFor, type Rec } from "@/lib/utils";

const ROUND_TYPES = ["screening", "technical", "leadership", "hr", "executive", "panel", "other"];
const PLATFORMS = ["zoom", "teams", "meet", "webex", "onsite", "phone", "other"];

export function DocLinks({ rev }: { rev: Rec | null | undefined }) {
  const download = useDownload();
  if (!rev) return <span className="text-ink-2">Not prepared</span>;
  return (
    <span className="flex flex-wrap items-center gap-2">
      <span>Revision {rev.revision_no}</span>
      {rev.pinned ? (
        <Badge tone="terrain" title="This exact revision is the one that was approved or sent">
          Pinned
        </Badge>
      ) : null}
      <Status value={rev.export_status} label={rev.export_status === "ok" ? "Files ready" : `Export ${humanize(rev.export_status).toLowerCase()}`} />
      {rev.pdf_document_id ? (
        <Button size="sm" onClick={() => download.mutate({ path: "/profile/documents/{doc_id}/download", opts: { path: { doc_id: rev.pdf_document_id } }, name: `${rev.filename_base}.pdf` })} data-testid="download-pdf">
          PDF
        </Button>
      ) : null}
      {rev.docx_document_id ? (
        <Button size="sm" onClick={() => download.mutate({ path: "/profile/documents/{doc_id}/download", opts: { path: { doc_id: rev.docx_document_id } }, name: `${rev.filename_base}.docx` })} data-testid="download-docx">
          Word
        </Button>
      ) : null}
    </span>
  );
}

export function PackageForm({ appId, hasResume }: { appId: string; hasResume: boolean }) {
  const variants = useGet<Rec>("/studio/variants");
  const [variant, setVariant] = useState("custom_jd");
  const [length, setLength] = useState("two_page");
  const [letter, setLetter] = useState(true);
  const [recipient, setRecipient] = useState("");
  const pack = useAct(() => api.post("/applications/{app_id}/package", { variant_key: variant, length, with_letter: letter, recipient_name: recipient || null }, { path: { app_id: appId } }), {
    success: "Documents prepared from your verified facts. Read them before you ask for approval.",
  });
  const list = (variants.data?.variants ?? []) as Rec[];
  return (
    <form
      className="grid items-end gap-4 md:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1.2fr)_auto]"
      onSubmit={(e) => {
        e.preventDefault();
        pack.mutate();
      }}
    >
      <Field label="Resume variant">
        {(p) => (
          <Select {...p} value={variant} onChange={(e) => setVariant(e.target.value)} data-testid="package-variant">
            {list.some((v) => v.key === "custom_jd") ? null : <option value="custom_jd">Custom for this job description</option>}
            {list.map((v) => (
              <option key={v.key} value={v.key}>
                {v.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Length">
        {(p) => (
          <Select {...p} value={length} onChange={(e) => setLength(e.target.value)}>
            {((variants.data?.lengths ?? ["one_page", "two_page", "executive"]) as string[]).map((l) => (
              <option key={l} value={l}>
                {humanize(l)}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Letter addressed to" optional>
        {(p) => <Input {...p} value={recipient} onChange={(e) => setRecipient(e.target.value)} maxLength={120} disabled={!letter} />}
      </Field>
      <Button type="submit" variant="primary" busy={pack.isPending} data-testid="package-build">
        {hasResume ? "Prepare again" : "Prepare documents"}
      </Button>
      <Checkbox label="Include a cover letter" checked={letter} onChange={(e) => setLetter(e.target.checked)} className="md:col-span-4" />
    </form>
  );
}

export function Questionnaire({ appId, q, locked }: { appId: string; q: Rec; locked: boolean }) {
  const questions = (q.questions ?? []) as Rec[];
  const items = new Map(((q.review_items ?? []) as Rec[]).map((i) => [i.key as string, i]));
  const [answers, setAnswers] = useState<Record<string, unknown>>(q.answers ?? {});
  useEffect(() => setAnswers(q.answers ?? {}), [q.answers, q.revision_no]);
  const review = useAct(() => api.post("/applications/{app_id}/questionnaire/review", { decisions: questions.map((x) => ({ key: x.key, answer: answers[x.key] ?? null, confirmed: true })) }, { path: { app_id: appId } }), {
    success: "Answers confirmed. They are stored as a new revision.",
  });
  if (questions.length === 0) return <p className="text-sm text-ink-2">This application has no screening questions.</p>;
  const open = [...items.values()].filter((i) => !i.resolved).length;
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        review.mutate();
      }}
      data-testid="questionnaire"
    >
      {open > 0 ? (
        <Notice tone="clearance" className="mb-3" title={`${open} answer${open === 1 ? " needs" : "s need"} your review`}>
          Answers that are unknown, sensitive or new are never filled in for you. Check each one and confirm.
        </Notice>
      ) : null}
      <ul className="flex flex-col gap-3">
        {questions.map((x) => {
          const item = items.get(x.key);
          const v = answers[x.key];
          return (
            <li key={x.key} className="rounded-md border border-rule bg-surface p-3">
              <Field label={x.text} hint={item ? `${item.resolved ? "Reviewed" : "Needs your review"}: ${item.reason}` : "Filled from an answer you stored earlier."}>
                {(p) =>
                  x.type === "boolean" ? (
                    <Select {...p} value={v === true ? "yes" : v === false ? "no" : ""} disabled={locked} onChange={(e) => setAnswers({ ...answers, [x.key]: e.target.value === "" ? null : e.target.value === "yes" })}>
                      <option value="">Not answered</option>
                      <option value="yes">Yes</option>
                      <option value="no">No</option>
                    </Select>
                  ) : x.type === "number" ? (
                    <Input
                      {...p}
                      inputMode="decimal"
                      disabled={locked}
                      value={v === null || v === undefined ? "" : String(v)}
                      onChange={(e) => setAnswers({ ...answers, [x.key]: e.target.value === "" ? null : Number.isNaN(Number(e.target.value)) ? e.target.value : Number(e.target.value) })}
                    />
                  ) : (
                    <Textarea {...p} rows={2} disabled={locked} value={v === null || v === undefined ? "" : String(v)} onChange={(e) => setAnswers({ ...answers, [x.key]: e.target.value })} />
                  )
                }
              </Field>
            </li>
          );
        })}
      </ul>
      {locked ? (
        <p className="mt-3 text-sm text-ink-2">These answers were sent with the application and can no longer be changed (revision {q.revision_no}).</p>
      ) : (
        <div className="mt-3 flex items-center justify-between gap-3">
          <p className="text-xs text-ink-2">Revision {q.revision_no}. Changing an answer after approval makes the approval invalid.</p>
          <Button type="submit" variant="primary" busy={review.isPending} data-testid="questionnaire-confirm">
            Confirm these answers
          </Button>
        </div>
      )}
    </form>
  );
}

export function Interviews({ appId, showList = true, showWorkspaceLink = true }: { appId: string; showList?: boolean; showWorkspaceLink?: boolean }) {
  const q = useGet<Rec>("/applications/{application_id}/interviews", { path: { application_id: appId } }, { enabled: showList });
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ round_name: "Round 1", round_type: "technical", scheduled_at: "", duration_min: "60", platform: "teams", meeting_url: "", interviewers: "", notes: "" });
  const add = useAct(
    () =>
      api.post(
        "/applications/{application_id}/interviews",
        {
          round_name: f.round_name,
          round_type: f.round_type,
          scheduled_at: f.scheduled_at ? new Date(f.scheduled_at).toISOString() : null,
          duration_min: Number(f.duration_min) || 60,
          platform: f.platform || null,
          meeting_url: f.meeting_url || null,
          interviewers: f.interviewers.split(",").map((x) => x.trim()).filter(Boolean),
          notes: f.notes,
        },
        { path: { application_id: appId } },
      ),
    { success: "Interview added to your calendar.", onDone: () => setOpen(false) },
  );
  return (
    <>
      {showList ? (
        <QueryState query={q} what="Interviews" isEmpty={(d) => (d.items as Rec[]).length === 0} empty={<p className="text-sm text-ink-2">No interview recorded for this application.</p>}>
          {(d) => (
            <ul className="flex flex-col gap-2">
              {(d.items as Rec[]).map((i) => (
                <Strip as="li" key={i.id} tone={toneFor(i.status)}>
                  <p className="font-semibold">
                    {i.round_name} <span className="font-normal text-ink-2">({humanize(i.round_type).toLowerCase()})</span>
                  </p>
                  <p className="text-sm">
                    {fmtDateTime(i.scheduled_at, "No time set")}
                    {i.scheduled_at ? ` (${relTime(i.scheduled_at)})` : ""}, {i.duration_min} minutes <Status value={i.status} />
                  </p>
                </Strip>
              ))}
            </ul>
          )}
        </QueryState>
      ) : null}
      <div className="mt-3 flex flex-wrap gap-2">
        {showWorkspaceLink ? (
          <LinkButton href={`/interviews/${appId}`} data-testid="open-workspace">
            Open the preparation workspace
          </LinkButton>
        ) : null}
        <Button onClick={() => setOpen(!open)} aria-expanded={open} data-testid="interview-add">
          Add an interview
        </Button>
      </div>
      {open ? (
        <form
          className="mt-3 grid gap-4 rounded-md border border-rule bg-surface p-4 sm:grid-cols-2 lg:grid-cols-4"
          onSubmit={(e) => {
            e.preventDefault();
            add.mutate();
          }}
        >
          <Field label="Round">{(p) => <Input {...p} value={f.round_name} onChange={(e) => setF({ ...f, round_name: e.target.value })} maxLength={120} />}</Field>
          <Field label="Kind">
            {(p) => (
              <Select {...p} value={f.round_type} onChange={(e) => setF({ ...f, round_type: e.target.value })}>
                {ROUND_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {humanize(t)}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Date and time" hint="In your device's time zone.">
            {(p) => <Input {...p} type="datetime-local" value={f.scheduled_at} onChange={(e) => setF({ ...f, scheduled_at: e.target.value })} data-testid="interview-when" />}
          </Field>
          <Field label="Minutes">{(p) => <Input {...p} inputMode="numeric" value={f.duration_min} onChange={(e) => setF({ ...f, duration_min: e.target.value })} />}</Field>
          <Field label="Where">
            {(p) => (
              <Select {...p} value={f.platform} onChange={(e) => setF({ ...f, platform: e.target.value })}>
                {PLATFORMS.map((t) => (
                  <option key={t} value={t}>
                    {humanize(t)}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Meeting link" optional>
            {(p) => <Input {...p} type="url" value={f.meeting_url} onChange={(e) => setF({ ...f, meeting_url: e.target.value })} />}
          </Field>
          <Field label="Interviewers" optional hint="Separate with commas." className="lg:col-span-2">
            {(p) => <Input {...p} value={f.interviewers} onChange={(e) => setF({ ...f, interviewers: e.target.value })} />}
          </Field>
          <div className="flex justify-end gap-2 sm:col-span-2 lg:col-span-4">
            <Button variant="ghost" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" busy={add.isPending} data-testid="interview-save">
              Add interview
            </Button>
          </div>
        </form>
      ) : null}
    </>
  );
}

export function Meta({ app }: { app: Rec }) {
  const [notes, setNotes] = useState<string>(app.notes ?? "");
  const [priority, setPriority] = useState<string>(app.priority ?? "normal");
  const [mode, setMode] = useState<string>(app.submission_mode ?? "approval");
  const [recipient, setRecipient] = useState<string>(app.recipient ?? "");
  useEffect(() => {
    setNotes(app.notes ?? "");
    setPriority(app.priority ?? "normal");
    setMode(app.submission_mode ?? "approval");
    setRecipient(app.recipient ?? "");
  }, [app.version, app.notes, app.priority, app.submission_mode, app.recipient]);
  const save = useAct(() => api.patch("/applications/{app_id}", { notes, priority, submission_mode: mode, ...(recipient !== (app.recipient ?? "") ? { recipient } : {}) }, { path: { app_id: app.id } }), { success: "Saved." });
  return (
    <form
      className="grid gap-4 md:grid-cols-3"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <Field label="Priority">
        {(p) => (
          <Select {...p} value={priority} onChange={(e) => setPriority(e.target.value)}>
            <option value="low">Low</option>
            <option value="normal">Normal</option>
            <option value="high">High</option>
          </Select>
        )}
      </Field>
      <Field
        label="How it is sent"
        hint={mode === "policy" ? "Only works while an enabled policy explicitly permits submitting without asking." : mode === "manual" ? "You submit on the employer's site and record it here." : "Each submission waits for your approval."}
      >
        {(p) => (
          <Select {...p} value={mode} onChange={(e) => setMode(e.target.value)} data-testid="submission-mode">
            <option value="approval">After my approval</option>
            <option value="manual">I submit it myself</option>
            <option value="policy">By policy, without asking</option>
          </Select>
        )}
      </Field>
      <Field label="Recipient" optional hint="Changing it makes an existing approval invalid.">
        {(p) => <Input {...p} value={recipient} onChange={(e) => setRecipient(e.target.value)} maxLength={320} />}
      </Field>
      <Field label="Your notes" className="md:col-span-3">
        {(p) => <Textarea {...p} rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} data-testid="application-notes" />}
      </Field>
      <div className="flex justify-end md:col-span-3">
        <Button type="submit" busy={save.isPending} data-testid="application-save">
          Save details
        </Button>
      </div>
    </form>
  );
}
