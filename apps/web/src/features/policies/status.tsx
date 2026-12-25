"use client";

import { Notice } from "@/components/ui/feedback";
import { Meter, Stat } from "@/components/ui/layout";
import { fmtDateTime, relTime, type Rec } from "@/lib/utils";
import { actionText } from "./model";

/** Today's limits, what is running and the emergency stop, as the server reports them. */
export function AutomationStatus({ status }: { status: Rec }) {
  const caps = (status.caps ?? {}) as Rec;
  const stop = (status.emergency_stop ?? {}) as Rec;
  const cap = (c: Rec | undefined) => `${c?.used ?? 0} of ${c?.limit ?? 0}`;
  return (
    <div data-testid="automation-status">
      {stop.active ? (
        <Notice tone="alert" title="The emergency stop is on" className="mb-4">
          <span data-testid="stop-state">No policy runs and nothing is sent or submitted{stop.at ? ` since ${fmtDateTime(stop.at)}` : ""}{stop.reason ? `. Reason: ${stop.reason}` : ""}.</span> An administrator can release it from the bar at the top of the page.
        </Notice>
      ) : (
        <p className="mb-4 text-sm text-ink-2" data-testid="stop-state">
          The emergency stop is off. &quot;Stop automation&quot; at the top of every page halts every policy run and every external action at once.
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div>
          <Stat label={`Applications today (${caps.timezone ?? "account time zone"})`} value={cap(caps.applications)} />
          <Meter value={caps.applications?.used ?? 0} max={Math.max(1, caps.applications?.limit ?? 1)} label={`${cap(caps.applications)} applications used today`} tone={caps.applications?.used >= caps.applications?.limit ? "alert" : "airway"} />
        </div>
        <div>
          <Stat label="E-mails today" value={cap(caps.emails)} />
          <Meter value={caps.emails?.used ?? 0} max={Math.max(1, caps.emails?.limit ?? 1)} label={`${cap(caps.emails)} e-mails used today`} tone={caps.emails?.used >= caps.emails?.limit ? "alert" : "airway"} />
        </div>
        <Stat label="Runs in progress" value={String(status.running ?? 0)} />
        <Stat label="Next scheduled run" value={status.next_run ? relTime(status.next_run.at) : "None"} note={status.next_run ? `${status.next_run.policy}, ${fmtDateTime(status.next_run.at)}` : "No enabled policy has a schedule"} />
      </div>
      <p className="mt-3 text-sm text-ink-2">
        Follow-ups: at most {caps.max_followups}, after {((caps.followup_business_days ?? []) as number[]).join(" and ")} business days. External actions are {((status.external_actions ?? []) as string[]).map((a) => actionText(a).toLowerCase()).join(" and ")}; everything else only prepares.
      </p>
    </div>
  );
}
