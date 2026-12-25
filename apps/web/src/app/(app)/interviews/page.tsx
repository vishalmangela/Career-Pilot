"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useDownload, useGet } from "@/lib/api/hooks";
import { Button, ConfirmButton, LinkButton } from "@/components/ui/button";
import { EmptyState, QueryState, Status } from "@/components/ui/feedback";
import { Field, Input, Select } from "@/components/ui/form";
import { PageHeader, Section, Strip } from "@/components/ui/layout";
import { DataTable } from "@/components/ui/table";
import { fmtDate, fmtDateTime, fmtTime, humanize, relTime, toneFor, type Rec } from "@/lib/utils";

const COACHABLE = new Set(["submitted", "confirmed", "screening", "interview_requested", "scheduled", "interviewing", "offer"]);

function AddEvent({ apps, onDone }: { apps: Rec[]; onDone: () => void }) {
  const [f, setF] = useState({ title: "", starts_at: "", ends_at: "", location: "", platform: "", application_id: "", reminder_minutes: "60" });
  const add = useAct(
    () =>
      api.post("/calendar/events", {
        title: f.title, starts_at: new Date(f.starts_at).toISOString(), ends_at: f.ends_at ? new Date(f.ends_at).toISOString() : null,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, location: f.location || null, platform: f.platform || null,
        application_id: f.application_id || null, reminder_minutes: Number(f.reminder_minutes) || 60,
      }),
    { success: "Added to your calendar.", onDone },
  );
  return (
    <form
      className="mb-4 grid gap-4 rounded-md border border-rule bg-surface p-4 sm:grid-cols-2 lg:grid-cols-4"
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
      data-testid="event-form"
    >
      <Field label="What" className="lg:col-span-2">{(p) => <Input {...p} value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} required maxLength={300} data-testid="event-title" />}</Field>
      <Field label="Starts" hint="In your device's time zone.">{(p) => <Input {...p} type="datetime-local" value={f.starts_at} onChange={(e) => setF({ ...f, starts_at: e.target.value })} required data-testid="event-start" />}</Field>
      <Field label="Ends" optional>{(p) => <Input {...p} type="datetime-local" value={f.ends_at} onChange={(e) => setF({ ...f, ends_at: e.target.value })} />}</Field>
      <Field label="About application" optional className="lg:col-span-2">
        {(p) => (
          <Select {...p} value={f.application_id} onChange={(e) => setF({ ...f, application_id: e.target.value })}>
            <option value="">None</option>
            {apps.map((a) => (
              <option key={a.id} value={a.id}>
                {a.title}, {a.employer}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Where" optional>{(p) => <Input {...p} value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} />}</Field>
      <Field label="Remind me, minutes before">{(p) => <Input {...p} inputMode="numeric" value={f.reminder_minutes} onChange={(e) => setF({ ...f, reminder_minutes: e.target.value })} />}</Field>
      <div className="flex justify-end gap-2 sm:col-span-2 lg:col-span-4">
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" busy={add.isPending} data-testid="event-save">
          Add to calendar
        </Button>
      </div>
    </form>
  );
}

export default function InterviewsPage() {
  const [upcoming, setUpcoming] = useState(true);
  const [adding, setAdding] = useState(false);
  const events = useGet<Rec[]>("/calendar/events", { query: { upcoming } });
  const apps = useGet<Rec[]>("/applications");
  const due = useGet<Rec>("/practice", { query: { due_only: true } });
  const download = useDownload();
  const cancel = useAct((id: string) => api.del("/calendar/events/{event_id}", { path: { event_id: id } }), { success: "Event cancelled." });
  const appName = (id: string | null) => {
    const a = (apps.data ?? []).find((x) => x.id === id);
    return a ? `${a.title}, ${a.employer}` : null;
  };
  const byDay = new Map<string, Rec[]>();
  for (const e of events.data ?? []) {
    const day = fmtDate(e.starts_at);
    byDay.set(day, [...(byDay.get(day) ?? []), e]);
  }
  return (
    <>
      <PageHeader title="Interview calendar and coach" lead="Your interviews and practice blocks, and a preparation workspace for every application." />

      <Section
        title="Calendar"
        actions={
          <>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" className="h-4 w-4 accent-(--airway)" checked={upcoming} onChange={(e) => setUpcoming(e.target.checked)} data-testid="events-upcoming" />
              Upcoming only
            </label>
            <Button variant="primary" onClick={() => setAdding(!adding)} aria-expanded={adding} data-testid="event-add">
              Add an event
            </Button>
          </>
        }
      >
        {adding ? <AddEvent apps={apps.data ?? []} onDone={() => setAdding(false)} /> : null}
        <QueryState query={events} what="Your calendar" empty={<EmptyState title={upcoming ? "Nothing is coming up" : "Your calendar is empty"}>Interviews you add to an application appear here, with a reminder before each.</EmptyState>}>
          {() => (
            <div className="flex flex-col gap-4" data-testid="calendar">
              {[...byDay.entries()].map(([day, rows]) => (
                <div key={day}>
                  <h3 className="mb-1 text-base">{day}</h3>
                  <ul className="flex flex-col gap-2">
                    {rows.map((e) => (
                      <Strip as="li" key={e.id} tone={e.status === "cancelled" ? "neutral" : e.interview_id ? "clearance" : "airway"} data-testid="calendar-event">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="min-w-0">
                            <p className="font-semibold break-words">
                              <span className="num">{fmtTime(e.starts_at)}</span> {e.title} {e.status !== "confirmed" ? <Status value={e.status} /> : null}
                            </p>
                            <p className="text-sm text-ink-2">
                              {relTime(e.starts_at)}
                              {e.ends_at ? `, until ${fmtTime(e.ends_at)}` : ""}, {e.timezone}
                              {e.platform ? `, ${humanize(e.platform)}` : ""}
                              {e.location ? `, ${e.location}` : ""}. Reminder {e.reminder_sent_at ? "sent" : e.reminder_at ? `at ${fmtDateTime(e.reminder_at)}` : "not set"}.
                            </p>
                            {e.application_id ? (
                              <p className="text-sm">
                                <Link href={`/interviews/${e.application_id}`}>Prepare: {appName(e.application_id) ?? "open the workspace"}</Link>
                              </p>
                            ) : null}
                          </div>
                          <span className="flex gap-2">
                            <Button size="sm" onClick={() => download.mutate({ path: "/calendar/events/{event_id}/ics", opts: { path: { event_id: e.id } }, name: "event.ics" })} data-testid="event-ics">
                              Calendar file
                            </Button>
                            {e.status !== "cancelled" ? <ConfirmButton label="Cancel" confirmLabel="Cancel event" explain="The event is marked cancelled and its reminder is dropped." onConfirm={() => cancel.mutate(e.id)} busy={cancel.isPending} /> : null}
                          </span>
                        </div>
                      </Strip>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          )}
        </QueryState>
      </Section>

      <Section
        title="Coach"
        lead="Each application has its own workspace: predicted questions, practice, mock interviews, feedback and live coaching."
        actions={due.data ? <span className="text-sm text-ink-2" data-testid="practice-due-count">{(due.data.items as Rec[]).length} practice item{(due.data.items as Rec[]).length === 1 ? "" : "s"} due today</span> : null}
      >
        <QueryState query={apps} what="Applications">
          {(rows) => (
            <DataTable
              testId="coach"
              rows={[...rows].sort((a, b) => Number(COACHABLE.has(b.status)) - Number(COACHABLE.has(a.status)))}
              rowKey={(r) => r.id}
              caption="Applications to prepare for"
              searchLabel="Search applications"
              emptyTitle="No application yet"
              emptyHint="Start an application from a posting to get a preparation workspace."
              columns={[
                { key: "title", header: "Role", value: (r) => r.title, cell: (r) => <span className="font-semibold">{r.title}</span> },
                { key: "employer", header: "Employer", value: (r) => r.employer, cell: (r) => r.employer },
                { key: "status", header: "Stage", value: (r) => r.status, cell: (r) => <Status value={r.status} /> },
                {
                  key: "open",
                  header: "Prepare",
                  cell: (r) => (
                    <LinkButton href={`/interviews/${r.id}`} size="sm" variant={toneFor(r.status) === "clearance" || COACHABLE.has(r.status) ? "primary" : "secondary"} data-testid="coach-open">
                      Open workspace
                    </LinkButton>
                  ),
                },
              ]}
            />
          )}
        </QueryState>
      </Section>
    </>
  );
}
