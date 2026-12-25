"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useDownload } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Status } from "@/components/ui/feedback";
import { Field, Textarea } from "@/components/ui/form";
import { KeyValue } from "@/components/ui/layout";
import { fmtDateTime, humanize, relTime, type Rec } from "@/lib/utils";

const ACTION_TEXT: Record<string, string> = {
  send_email: "Send an e-mail",
  submit_application: "Submit an application",
};

export function actionText(action: string | undefined): string {
  return action ? (ACTION_TEXT[action] ?? humanize(action)) : "Action";
}

/** One line on what would happen and to whom. Used on the dashboard and as the heading of the full card. */
export function ApprovalSummary({ approval, compact }: { approval: Rec; compact?: boolean }) {
  const action = (approval.action_type ?? approval.action) as string;
  const s = (approval.summary ?? {}) as Rec;
  return (
    <div className="min-w-0">
      <p className="font-semibold">
        {actionText(action)} to <span className="break-all">{approval.target}</span>
      </p>
      {s.subject ? <p className="truncate text-sm text-ink-2">Subject: {s.subject}</p> : null}
      {s.job_title ? (
        <p className="text-sm text-ink-2">
          {s.job_title}, {s.employer}
        </p>
      ) : null}
      {compact && approval.application_id ? (
        <p className="text-sm">
          <Link href="/approvals">Review before deciding</Link>
        </p>
      ) : null}
    </div>
  );
}

/**
 * Everything an approval binds to: the exact recipient, the action, each file with its hash, the content
 * hash and when the approval lapses. Approving anything else is not possible: if the content changes, the
 * server invalidates the approval.
 */
export function ApprovalCard({ approval }: { approval: Rec }) {
  const [note, setNote] = useState("");
  const b = (approval.binding ?? {}) as Rec;
  const s = (approval.summary ?? {}) as Rec;
  const files = (b.files ?? []) as Rec[];
  const pending = approval.status === "pending";
  const download = useDownload();
  const decide = useAct((decision: "approve" | "reject") => api.post("/approvals/{approval_id}/decision", { decision, note }, { path: { approval_id: approval.id } }), {
    success: (_r, d) => (d === "approve" ? "Approved. The action can now be carried out once." : "Rejected. Nothing will be sent."),
  });
  return (
    <div data-testid="approval-card" data-approval-id={approval.id}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <ApprovalSummary approval={approval} />
        <Status value={approval.status} label={approval.status === "pending" ? "Waiting for you" : undefined} />
      </div>

      <KeyValue
        className="mt-3"
        columns={3}
        items={[
          ["Action", actionText(b.action ?? approval.action_type)],
          ["Exact recipient", <span key="r" className="break-all" data-testid="approval-recipient">{b.recipient ?? approval.target}</span>],
          ["Expires", <span key="e" data-testid="approval-expiry">{fmtDateTime(approval.expires_at)} ({relTime(approval.expires_at)})</span>],
          ["Content hash (SHA-256)", <code key="h" className="break-all text-xs" data-testid="approval-hash">{b.content_hash ?? "none"}</code>],
          ["Requested", `${fmtDateTime(approval.created_at)} by ${String(approval.requested_by ?? "").startsWith("user:") ? "you or a member" : approval.requested_by}`],
          ...(s.from ? ([["From", <span key="f" className="break-all">{s.from}</span>]] as Array<[string, React.ReactNode]>) : []),
          ...(Array.isArray(s.cc) && s.cc.length ? ([["Copy to", s.cc.join(", ")]] as Array<[string, React.ReactNode]>) : []),
          ...(approval.decided_at ? ([["Decided", fmtDateTime(approval.decided_at)]] as Array<[string, React.ReactNode]>) : []),
          ...(approval.invalidated_reason ? ([["No longer valid because", approval.invalidated_reason]] as Array<[string, React.ReactNode]>) : []),
        ]}
      />

      <div className="mt-3">
        <p className="text-xs font-semibold text-ink-2">Files that would be sent</p>
        {files.length === 0 ? (
          <p className="text-sm" data-testid="approval-files">No attachments.</p>
        ) : (
          <ul className="mt-1 flex flex-col gap-1 text-sm" data-testid="approval-files">
            {files.map((f) => (
              <li key={f.sha256} className="flex flex-wrap items-baseline gap-x-3">
                <button type="button" className="break-all text-left font-semibold text-airway hover:underline" onClick={() => download.mutate({ path: "/profile/documents/{doc_id}/download", opts: { path: { doc_id: f.document_id } }, name: f.filename })}>
                  {f.filename}
                </button>
                <code className="break-all text-xs text-ink-2">SHA-256 {f.sha256}</code>
              </li>
            ))}
          </ul>
        )}
      </div>

      {s.preview ? (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-semibold text-airway">Read the full message</summary>
          <pre className="mt-2 max-h-80 overflow-auto rounded-sm border border-rule bg-sunken/50 p-3 font-sans text-sm whitespace-pre-wrap">{s.preview}</pre>
        </details>
      ) : null}

      {approval.application_id ? (
        <p className="mt-2 text-sm">
          <Link href={`/applications/${approval.application_id}`}>Open the application</Link>
        </p>
      ) : null}

      {pending ? (
        <div className="mt-4 flex flex-wrap items-end gap-3 border-t border-rule pt-3">
          <Field label="Note" optional className="min-w-56 flex-1">
            {(p) => <Textarea {...p} rows={1} value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} />}
          </Field>
          <Button variant="clearance" busy={decide.isPending && decide.variables === "approve"} disabled={decide.isPending} onClick={() => decide.mutate("approve")} data-testid="approve">
            Approve this exact action
          </Button>
          <Button variant="danger" busy={decide.isPending && decide.variables === "reject"} disabled={decide.isPending} onClick={() => decide.mutate("reject")} data-testid="reject">
            Reject
          </Button>
        </div>
      ) : approval.decision_note ? (
        <p className="mt-2 text-sm text-ink-2">Note: {approval.decision_note}</p>
      ) : null}
    </div>
  );
}
