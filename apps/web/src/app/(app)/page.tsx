"use client";

import Link from "next/link";
import { useGet } from "@/lib/api/hooks";
import { LinkButton } from "@/components/ui/button";
import { Badge, EmptyState, QueryState, Status } from "@/components/ui/feedback";
import { Meter, PageHeader, Section, Stat, Strip } from "@/components/ui/layout";
import { fmtDateTime, fmtMs, humanize, plural, relTime, toneFor, type Rec } from "@/lib/utils";
import { ApprovalSummary } from "@/features/approvals/summary";

export default function DashboardPage() {
  const q = useGet<Rec>("/dashboard", undefined, { refetchInterval: 60_000 });
  return (
    <>
      <PageHeader title="Dashboard" lead="What needs you now, what is scheduled, and what the agents did. Counts come straight from your records." />
      <QueryState query={q} what="The dashboard" lines={6}>
        {(d) => {
          const total = (d.kanban as Rec[]).reduce((n, k) => n + (k.count as number), 0);
          return (
            <>
              <div className="mb-8 grid grid-cols-2 gap-x-6 gap-y-5 sm:grid-cols-3 lg:grid-cols-5" data-testid="dashboard-counts">
                <Stat label="Waiting for your approval" value={d.counts.pending_approvals} tone={d.counts.pending_approvals > 0 ? "clearance" : undefined} />
                <Stat label="Upcoming interviews" value={d.counts.upcoming_interviews} />
                <Stat label="Applications" value={d.counts.applications} note={`${d.counts.submitted} submitted`} />
                <Stat label="Active postings" value={d.counts.active_jobs} />
                <Stat label="Sent today" value={`${d.caps.applications.used} / ${d.caps.applications.limit}`} note={`applications, ${d.caps.emails.used} / ${d.caps.emails.limit} e-mails (${d.caps.timezone})`} />
              </div>

              {(d.risks as Rec[]).length > 0 ? (
                <Section title="Needs attention" id="risks">
                  <ul className="flex flex-col gap-2">
                    {(d.risks as Rec[]).map((r) => (
                      <Strip as="li" key={r.key} tone={toneFor(r.severity)}>
                        <div className="flex flex-wrap items-center justify-between gap-3">
                          <p className="text-sm">
                            <span className="font-semibold">{r.text}</span>
                          </p>
                          {r.link ? (
                            <LinkButton href={r.link} size="sm">
                              Review
                            </LinkButton>
                          ) : null}
                        </div>
                      </Strip>
                    ))}
                  </ul>
                </Section>
              ) : null}

              <div className="grid gap-x-10 lg:grid-cols-2">
                <Section title="Waiting for your approval" id="approvals" actions={<LinkButton href="/approvals" size="sm">All approvals</LinkButton>}>
                  {(d.pending_approvals as Rec[]).length === 0 ? (
                    <EmptyState title="Nothing is waiting">When an e-mail or an application is ready to go out, it stops here until you approve it.</EmptyState>
                  ) : (
                    <ul className="flex flex-col gap-2">
                      {(d.pending_approvals as Rec[]).map((a) => (
                        <Strip as="li" key={a.id} tone="clearance">
                          <ApprovalSummary approval={a} compact />
                          <p className="mt-1 text-xs text-ink-2">Expires {relTime(a.expires_at)}</p>
                        </Strip>
                      ))}
                    </ul>
                  )}
                </Section>

                <Section title="Upcoming interviews" id="interviews" actions={<LinkButton href="/interviews" size="sm">Calendar and coach</LinkButton>}>
                  {(d.upcoming_interviews as Rec[]).length === 0 ? (
                    <EmptyState title="No interviews scheduled">Interviews you add to an application appear here with a link to its preparation workspace.</EmptyState>
                  ) : (
                    <ul className="flex flex-col gap-2">
                      {(d.upcoming_interviews as Rec[]).map((i) => (
                        <Strip as="li" key={i.id} tone="terrain">
                          <p className="font-semibold">
                            <Link href={`/interviews/${i.application_id}`}>{i.role}</Link>
                          </p>
                          <p className="text-sm text-ink-2">
                            {i.employer}, {i.round}
                          </p>
                          <p className="text-sm">
                            {fmtDateTime(i.at)} ({relTime(i.at)}){i.platform ? ` on ${humanize(i.platform)}` : ""}
                          </p>
                        </Strip>
                      ))}
                    </ul>
                  )}
                </Section>
              </div>

              <Section title="Pipeline" id="pipeline" lead={`${plural(total, "application")} by stage.`} actions={<LinkButton href="/applications" size="sm">Open applications</LinkButton>}>
                {total === 0 ? (
                  <EmptyState title="No applications yet" action={<LinkButton href="/jobs" variant="primary">Find postings</LinkButton>}>
                    Pick a posting to start an application. Its stage will show here.
                  </EmptyState>
                ) : (
                  <ol className="grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-3" data-testid="pipeline">
                    {(d.kanban as Rec[]).filter((k) => k.count > 0).map((k) => (
                      <li key={k.status} className="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)_2rem] items-center gap-2 text-sm">
                        <span className="truncate">{humanize(k.status)}</span>
                        <Meter value={k.count} max={total} label={`${humanize(k.status)}: ${k.count} of ${total}`} tone={toneFor(k.status) === "neutral" ? "airway" : toneFor(k.status)} />
                        <span className="num text-right font-semibold">{k.count}</span>
                      </li>
                    ))}
                  </ol>
                )}
              </Section>

              <div className="grid gap-x-10 lg:grid-cols-2">
                <Section title="Agent activity" id="activity" actions={<LinkButton href="/agents" size="sm">All agents</LinkButton>}>
                  {(d.agent_activity as Rec[]).length === 0 ? (
                    <EmptyState title="No agent has run yet" />
                  ) : (
                    <ul className="flex flex-col divide-y divide-rule rounded-md border border-rule bg-surface">
                      {(d.agent_activity as Rec[]).slice(0, 8).map((a) => (
                        <li key={a.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                          <span className="font-semibold">{humanize(a.agent)}</span>
                          <span className="flex items-center gap-2 text-xs text-ink-2">
                            <Status value={a.status} />
                            <Badge title="How the result was produced">{humanize(a.engine)}</Badge>
                            <span className="num">{fmtMs(a.latency_ms)}</span>
                            <span>{relTime(a.at)}</span>
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </Section>

                <Section title="Recent decisions" id="decisions" lead="What an agent decided and the evidence it used." actions={<LinkButton href="/audit" size="sm">Audit log</LinkButton>}>
                  {(d.decisions as Rec[]).length === 0 ? (
                    <EmptyState title="No decisions recorded yet" />
                  ) : (
                    <ul className="flex flex-col divide-y divide-rule rounded-md border border-rule bg-surface">
                      {(d.decisions as Rec[]).slice(0, 8).map((x) => (
                        <li key={x.run_id} className="px-3 py-2 text-sm">
                          <p>
                            <span className="font-semibold">{humanize(x.agent)}</span> <span className="text-ink-2">{relTime(x.at)}</span>
                          </p>
                          <p className="break-words text-ink-2">{x.decision}</p>
                          {(x.evidence as unknown[]).length > 0 ? <p className="text-xs text-ink-2">{plural((x.evidence as unknown[]).length, "piece")} of evidence</p> : null}
                        </li>
                      ))}
                    </ul>
                  )}
                </Section>
              </div>
            </>
          );
        }}
      </QueryState>
    </>
  );
}
