"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import { keyFor, useAct, useGet } from "@/lib/api/hooks";
import { ConfirmButton, LinkButton } from "@/components/ui/button";
import { QueryState } from "@/components/ui/feedback";
import { PageHeader, Section } from "@/components/ui/layout";
import { MockRunner } from "@/features/interviews/mock";
import { InterviewPanel } from "@/features/panel/panel";
import { fmtDateTime, humanize, type Rec } from "@/lib/utils";

function History({ session }: { session: Rec }) {
  const path = { path: { session_id: session.id as string } };
  const q = useGet<Rec>("/interview/sessions/{session_id}/history", path);
  const drop = useAct(() => api.del<Rec>("/interview/sessions/{session_id}/history", path), { success: (r) => `History deleted: ${r.deleted} turn(s). Nothing more is stored for this session.` });
  return (
    <Section
      title="Encrypted history"
      lead={`You switched history on for this session. It is encrypted and is deleted on ${fmtDateTime(session.history_expires_at)}.`}
      actions={<ConfirmButton label="Delete the history now" confirmLabel="Delete history" explain="All stored turns of this session are deleted and history is switched off. This cannot be undone." onConfirm={() => drop.mutate()} busy={drop.isPending} variant="danger" size="md" testId="history-delete" />}
    >
      <QueryState query={q} what="The history" isEmpty={(d) => (d.items as Rec[]).length === 0} empty={<p className="text-sm text-ink-2">No turn has been stored yet.</p>}>
        {(d) => (
          <ol className="flex flex-col gap-2" data-testid="session-history">
            {(d.items as Rec[]).map((t) => (
              <li key={t.turn_no} className="rounded-md border border-rule bg-surface p-3 text-sm">
                <p className="font-semibold">
                  {t.turn_no}. {t.question}
                </p>
                <p className="mt-1 whitespace-pre-wrap">{t.answer}</p>
              </li>
            ))}
          </ol>
        )}
      </QueryState>
    </Section>
  );
}

export default function SessionPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const qc = useQueryClient();
  const path = { path: { session_id: sessionId } };
  const q = useGet<Rec>("/interview/sessions/{session_id}", path);
  return (
    <QueryState query={q} what="This session" lines={6}>
      {(s) => (
        <div data-testid="session-page" data-mode={s.mode}>
          <p className="mb-2 text-sm">
            <Link href={`/interviews/${s.application_id}?tab=sessions`}>Back to the preparation workspace</Link>
          </p>
          <PageHeader
            title={s.mode === "mock" ? "Mock interview" : s.mode === "live" ? "Live coaching" : "Typed questions"}
            lead={`Started ${fmtDateTime(s.started_at)}. Answering as ${humanize(s.config?.persona ?? "architect").toLowerCase()}.`}
            actions={
              s.mode === "mock" ? null : (
                <LinkButton href={`/present/${s.application_id}?session=${s.id}`} target="_blank" rel="noopener" data-testid="open-presentation">
                  Open the presentation view
                </LinkButton>
              )
            }
          />
          <div className="max-w-4xl">
            {s.mode === "mock" ? <MockRunner session={s} onChanged={() => void qc.invalidateQueries({ queryKey: keyFor("/interview/sessions/{session_id}", path) })} /> : <InterviewPanel sessionId={sessionId} />}
          </div>
          {s.history_enabled ? <History session={s} /> : null}
        </div>
      )}
    </QueryState>
  );
}
