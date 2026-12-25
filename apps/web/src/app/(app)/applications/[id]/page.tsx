"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useDownload, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton } from "@/components/ui/button";
import { EmptyState, Evidence, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { KeyValue, PageHeader, Panel, Section, Strip } from "@/components/ui/layout";
import { DocLinks, Interviews, Meta, PackageForm, Questionnaire } from "@/features/applications/parts";
import { ApprovalCard } from "@/features/approvals/summary";
import { ScoreCell } from "@/features/jobs/score";
import { fmtDateTime, humanize, shortHash, toneFor, type Rec } from "@/lib/utils";

const FINAL = new Set(["withdrawn", "closed", "rejected"]);

export default function ApplicationPage() {
  const { id } = useParams<{ id: string }>();
  const q = useGet<Rec>("/applications/{app_id}", { path: { app_id: id } });
  const [reason, setReason] = useState("");
  const [manualRef, setManualRef] = useState("");
  const download = useDownload();
  const transition = useAct((to: string) => api.post("/applications/{app_id}/transition", { to, reason }, { path: { app_id: id } }), {
    success: (_r, to) => `Moved to ${humanize(to).toLowerCase()}.`,
    onDone: () => setReason(""),
  });
  const requestApproval = useAct(() => api.post("/applications/{app_id}/approval", undefined, { path: { app_id: id } }), { success: "Approval requested. Review the exact package below." });
  const submit = useAct(() => api.post<Rec>("/applications/{app_id}/submit", undefined, { path: { app_id: id } }), {
    success: (r) => `Submission ${humanize(String(r.state ?? r.status ?? "started")).toLowerCase()}.`,
  });
  const confirmManual = useAct(() => api.post("/applications/{app_id}/confirm-manual", { reference: manualRef, note: "" }, { path: { app_id: id } }), { success: "Recorded as submitted by you." });
  const reconcile = useAct((attemptId: string) => api.post("/submissions/{attempt_id}/reconcile", undefined, { path: { attempt_id: attemptId } }), { success: "Checked with the destination." });
  const followups = useAct(() => api.post<Rec>("/applications/{app_id}/followups", undefined, { path: { app_id: id } }), {
    success: "Follow-ups scheduled as drafts. Each one still needs your approval before it is sent.",
  });

  return (
    <QueryState query={q} what="This application" lines={8}>
      {(a) => {
        const approvals = (a.approvals ?? []) as Rec[];
        const pendingApproval = approvals.find((x) => x.status === "pending" && x.action_type === "submit_application");
        const approved = approvals.find((x) => x.status === "approved" && x.action_type === "submit_application");
        const submitted = Boolean(a.submitted_at);
        const pkg = (a.package ?? {}) as Rec;
        const files = (pkg.files ?? []) as Rec[];
        const attempts = (a.attempts ?? []) as Rec[];
        const receipts = (a.receipts ?? []) as Rec[];
        const allowed = (a.allowed_transitions ?? []) as string[];
        const openItems = ((a.questionnaire?.review_items ?? []) as Rec[]).filter((i) => !i.resolved).length;
        const problems = ((pkg.problems ?? []) as unknown[]).map((p) => (typeof p === "string" ? p : ((p as Rec).message ?? JSON.stringify(p))));
        return (
          <>
            <p className="mb-2 text-sm">
              <Link href="/applications">Applications</Link>
            </p>
            <PageHeader
              title={a.job.title}
              lead={
                <>
                  {a.job.employer}
                  {a.job.location ? `, ${a.job.location}` : ""}. <Link href={`/jobs/${a.job.id}`}>Open the posting</Link>
                </>
              }
              actions={<Status value={a.status} className="px-2 py-1 text-sm" />}
            />

            <div className="mb-8 grid gap-6 lg:grid-cols-[minmax(0,1fr)_16rem]">
              <div data-testid="next-step">
                {submitted ? (
                  <Notice tone="terrain" title={`Submitted ${fmtDateTime(a.submitted_at)}`}>
                    The documents below are the exact ones that were sent. They are pinned and cannot change.
                  </Notice>
                ) : !a.resume ? (
                  <Notice title="Next: prepare the documents">Choose a variant and a length. The resume and letter are written only from facts you verified and allowed in documents.</Notice>
                ) : !pkg.ready ? (
                  <Notice tone="caution" title="The package is not ready">
                    {problems.join("; ") || (openItems ? "Some screening answers need your review." : "Something is missing.")}
                  </Notice>
                ) : pendingApproval ? (
                  <Notice tone="clearance" title="Waiting for your approval">
                    Review the exact recipient, files and hash under Approvals, then approve or reject.
                  </Notice>
                ) : approved ? (
                  <Notice
                    tone="terrain"
                    title="Approved. Ready to send."
                    action={
                      a.connector_key === "manual" ? null : (
                        <Button variant="primary" onClick={() => submit.mutate()} busy={submit.isPending} data-testid="submit-application">
                          Submit now
                        </Button>
                      )
                    }
                  >
                    {a.connector_key === "manual" ? "This employer has no authorised submission channel. Submit on their site, then record it below." : `It will be sent once to ${pkg.recipient}.`}
                  </Notice>
                ) : (
                  <Notice
                    title="Next: ask for approval"
                    action={
                      <Button variant="clearance" onClick={() => requestApproval.mutate()} busy={requestApproval.isPending} data-testid="request-approval">
                        Request approval
                      </Button>
                    }
                  >
                    The package is ready. Nothing is sent until you approve this exact content for this exact recipient.
                  </Notice>
                )}
                {!submitted && a.connector_key === "manual" && a.resume ? (
                  <div className="mt-3 flex flex-wrap items-end gap-3 rounded-md border border-rule bg-surface p-3">
                    {pkg.manual_link ? (
                      <a href={pkg.manual_link} target="_blank" rel="noreferrer noopener" className="text-sm font-semibold">
                        Open the employer&apos;s application page
                      </a>
                    ) : null}
                    <Field label="Confirmation reference" optional className="min-w-48 flex-1">
                      {(p) => <Input {...p} value={manualRef} onChange={(e) => setManualRef(e.target.value)} maxLength={200} />}
                    </Field>
                    <Button onClick={() => confirmManual.mutate()} busy={confirmManual.isPending} data-testid="confirm-manual">
                      I submitted it myself
                    </Button>
                  </div>
                ) : null}
              </div>
              <ScoreCell match={a.job.match} />
            </div>

            <Section title="Documents" id="documents" lead={humanize(a.documents_state)}>
              <Panel>
                <KeyValue
                  columns={2}
                  items={[
                    [a.resume ? `Resume: ${a.resume.name}` : "Resume", <DocLinks key="r" rev={a.resume?.revision} />],
                    [a.cover_letter ? `Cover letter: ${a.cover_letter.name}` : "Cover letter", <DocLinks key="l" rev={a.cover_letter?.revision} />],
                    [
                      "Recipient",
                      <span key="rc" className="break-all">
                        {pkg.recipient ?? "Not set"}
                      </span>,
                    ],
                    [
                      "Package hash (SHA-256)",
                      <code key="h" className="text-xs break-all">
                        {pkg.content_hash ?? "none"}
                      </code>,
                    ],
                  ]}
                />
                {files.length ? (
                  <ul className="mt-3 flex flex-col gap-1 border-t border-rule pt-3 text-sm" data-testid="package-files">
                    {files.map((f) => (
                      <li key={f.sha256} className="flex flex-wrap items-baseline gap-x-3">
                        <button
                          type="button"
                          className="text-left font-semibold break-all text-airway hover:underline"
                          onClick={() => download.mutate({ path: "/profile/documents/{doc_id}/download", opts: { path: { doc_id: f.document_id } }, name: f.filename })}
                        >
                          {f.filename}
                        </button>
                        <code className="text-xs text-ink-2">SHA-256 {shortHash(f.sha256, 20)}</code>
                      </li>
                    ))}
                  </ul>
                ) : null}
                {a.resume ? (
                  <p className="mt-3 text-sm">
                    <Link href={`/studio?resume=${a.resume.id}`}>Open this resume in the studio</Link> to read it, compare revisions or see the parse report.
                  </p>
                ) : null}
              </Panel>
              {!submitted ? (
                <Panel className="mt-3">
                  <PackageForm appId={id} hasResume={Boolean(a.resume)} />
                </Panel>
              ) : null}
            </Section>

            <Section title="Screening questions" id="questions">
              {a.questionnaire ? <Questionnaire appId={id} q={a.questionnaire} locked={submitted} /> : <p className="text-sm text-ink-2">No questionnaire yet. It is created when the documents are prepared.</p>}
            </Section>

            <Section title="Approvals" id="approvals" lead="An approval covers one exact package. Any change to the recipient, files or answers makes it invalid.">
              {approvals.length === 0 ? (
                <EmptyState title="No approval has been requested">Prepare the documents first, then request approval.</EmptyState>
              ) : (
                <ul className="flex flex-col gap-3">
                  {approvals.map((x) => (
                    <Strip as="li" key={x.id} tone={x.status === "pending" ? "clearance" : toneFor(x.status)}>
                      <ApprovalCard approval={x} />
                    </Strip>
                  ))}
                </ul>
              )}
            </Section>

            <Section title="Submission" id="submission">
              {attempts.length === 0 ? (
                <p className="text-sm text-ink-2">Nothing has been sent.</p>
              ) : (
                <ul className="flex flex-col gap-2" data-testid="attempts">
                  {attempts.map((t) => (
                    <Strip as="li" key={t.id} tone={toneFor(t.state)}>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p className="text-sm">
                          <span className="font-semibold">{humanize(t.connector)}</span> <Status value={t.state} /> {t.external_ref ? `reference ${t.external_ref}` : "no reference yet"}. Sent {t.dispatch_count} time
                          {t.dispatch_count === 1 ? "" : "s"}, checked {t.reconcile_count} time{t.reconcile_count === 1 ? "" : "s"}.
                        </p>
                        {t.state !== "confirmed" ? (
                          <Button size="sm" onClick={() => reconcile.mutate(t.id)} busy={reconcile.isPending}>
                            Check with the destination
                          </Button>
                        ) : null}
                      </div>
                      {t.last_error ? <p className="text-sm text-alert">Last error: {t.last_error}</p> : null}
                      {t.state === "uncertain" ? <p className="text-sm text-caution">The destination did not confirm. It is not sent again until the outcome is known, so a duplicate cannot happen.</p> : null}
                    </Strip>
                  ))}
                </ul>
              )}
              {receipts.length ? (
                <ul className="mt-3 flex flex-col gap-1 text-sm" data-testid="receipts">
                  {receipts.map((r) => (
                    <li key={r.id} className="flex flex-wrap items-center gap-2">
                      Receipt <code>{r.external_ref}</code> ({humanize(r.kind).toLowerCase()}), {fmtDateTime(r.received_at)} <Evidence label={r.evidence_label} />
                    </li>
                  ))}
                </ul>
              ) : null}
              {submitted ? (
                <div className="mt-3">
                  <Button onClick={() => followups.mutate()} busy={followups.isPending} data-testid="schedule-followups">
                    Schedule follow-ups
                  </Button>
                </div>
              ) : null}
            </Section>

            <Section title="Interviews" id="interviews">
              <Interviews appId={id} />
            </Section>

            <Section title="Timeline" id="timeline">
              <ol className="flex flex-col border-l-2 border-rule pl-4" data-testid="timeline">
                {((a.timeline ?? []) as Rec[]).map((t, i) => (
                  <li key={i} className="relative pb-4 text-sm last:pb-0">
                    <span aria-hidden className="absolute top-1.5 -left-[21px] h-2.5 w-2.5 rounded-full border-2 border-paper" style={{ background: `var(--${toneFor(t.to) === "neutral" ? "ink-2" : toneFor(t.to)})` }} />
                    <p>
                      <span className="font-semibold">{t.kind === "created" ? "Application started" : t.from ? `${humanize(t.from)} to ${humanize(t.to).toLowerCase()}` : humanize(t.to ?? t.kind)}</span>{" "}
                      <span className="text-ink-2">
                        {fmtDateTime(t.at)}, by {String(t.actor ?? "").startsWith("user:") ? "you or a member" : humanize(String(t.actor ?? "system").replace(/^[a-z]+:/, ""))}
                      </span>
                    </p>
                    {t.detail?.reason ? <p className="text-ink-2">{t.detail.reason}</p> : null}
                    {t.detail?.external_ref ? (
                      <p className="flex flex-wrap items-center gap-2 text-ink-2">
                        Reference {t.detail.external_ref} {t.detail.evidence ? <Evidence label={t.detail.evidence} /> : null}
                      </p>
                    ) : null}
                  </li>
                ))}
              </ol>
            </Section>

            <Section title="Move to another stage" id="move" lead="Record what happened outside the product: a reply, a rejection, a withdrawal.">
              {allowed.length === 0 ? (
                <p className="text-sm text-ink-2">No move is possible from this stage.</p>
              ) : (
                <div className="flex flex-wrap items-end gap-3">
                  <Field label="Reason" optional className="min-w-56 flex-1">
                    {(p) => <Input {...p} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />}
                  </Field>
                  {allowed.map((s) =>
                    FINAL.has(s) ? (
                      <ConfirmButton
                        key={s}
                        size="md"
                        label={humanize(s)}
                        confirmLabel={`Mark as ${humanize(s).toLowerCase()}`}
                        explain={`The application moves to ${humanize(s).toLowerCase()}.`}
                        onConfirm={() => transition.mutate(s)}
                        busy={transition.isPending}
                        testId={`transition-${s}`}
                      />
                    ) : (
                      <Button key={s} onClick={() => transition.mutate(s)} busy={transition.isPending && transition.variables === s} data-testid={`transition-${s}`}>
                        {humanize(s)}
                      </Button>
                    ),
                  )}
                </div>
              )}
            </Section>

            <Section title="Details" id="details">
              <Panel>
                <Meta app={a} />
              </Panel>
            </Section>
          </>
        );
      }}
    </QueryState>
  );
}
