"use client";

import { useGet } from "@/lib/api/hooks";
import { Notice, QueryState, Status } from "@/components/ui/feedback";
import { InterviewPanel } from "@/features/panel/panel";
import { fmtDateTime, humanize, type Rec } from "@/lib/utils";

/**
 * The view meant for a window that may be shared. It asks the API only for the presentation projection
 * of the workspace, which is built from an allow-list on the server: no private notes, no gaps, no
 * research, no meeting links and no interviewer details ever reach this component.
 *
 * It is a normal, visible window. If it is shared, other participants see it.
 */
export function PresentationView({ applicationId, sessionId, preview = false }: { applicationId: string; sessionId?: string | null; preview?: boolean }) {
  const q = useGet<Rec>("/applications/{application_id}/workspace", { path: { application_id: applicationId }, query: { view: "presentation" } });
  return (
    <QueryState query={q} what="The presentation view">
      {(v) => (
        <div data-testid="presentation-view" data-view={v.view} className="flex flex-col gap-4">
          <Notice tone="caution" title="This view is visible when you share your screen" className={preview ? "" : "text-base"}>
            <span data-testid="screen-share-warning">{v.screen_share_warning}</span>
          </Notice>
          <header>
            <h1 className={preview ? "text-xl" : "text-3xl"}>{v.job.title}</h1>
            <p className="text-ink-2">
              {v.job.employer}
              {v.job.location ? `, ${v.job.location}` : ""}
            </p>
          </header>
          {((v.interviews ?? []) as Rec[]).length ? (
            <ul className="flex flex-col gap-1 text-sm" aria-label="Interview rounds">
              {(v.interviews as Rec[]).map((i) => (
                <li key={i.id} className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold">{i.round_name}</span> ({humanize(i.round_type).toLowerCase()}), {fmtDateTime(i.scheduled_at, "no time set")}, {i.duration_min} minutes <Status value={i.status} />
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-ink-2">No interview round is recorded.</p>
          )}
          {sessionId ? (
            <InterviewPanel sessionId={sessionId} compact />
          ) : preview ? null : (
            <p className="text-sm text-ink-2">Open this view from a session to show its current question and answer here.</p>
          )}
        </div>
      )}
    </QueryState>
  );
}
