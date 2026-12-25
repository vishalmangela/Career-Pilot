"use client";

import Link from "next/link";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Badge, Notice, QueryState, Status } from "@/components/ui/feedback";
import { Select } from "@/components/ui/form";
import { KeyValue, Meter, Panel, Section, Stat, Strip } from "@/components/ui/layout";
import { Interviews } from "@/features/applications/parts";
import { fmtDateTime, fmtNumber, fmtPct, humanize, relTime, toneFor, type Rec } from "@/lib/utils";

export function Readiness({ appId }: { appId: string }) {
  const q = useGet<Rec>("/applications/{application_id}/readiness", { path: { application_id: appId } });
  return (
    <QueryState query={q} what="Readiness">
      {(r) => (
        <Panel data-testid="readiness">
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Readiness" value={humanize(r.level ?? "not measured")} note={r.label} />
            <Stat label="Latest mock score" value={r.overall === null || r.overall === undefined ? "No session yet" : `${fmtNumber(r.overall, 0)} of 100`} note={`${r.sessions} scored session${r.sessions === 1 ? "" : "s"}${r.trend !== null && r.trend !== undefined ? `, change ${r.trend > 0 ? "+" : ""}${fmtNumber(r.trend, 1)}` : ""}`} />
            <Stat label="Questions practised" value={fmtPct(r.practised_share, 1)} note={Object.entries((r.library ?? {}) as Record<string, number>).map(([k, v]) => `${v} ${humanize(k).toLowerCase()}`).join(", ") || "Library not built"} />
            <Stat label="Practice due today" value={r.practice_due_today} />
          </div>
          <p className="mt-3 text-xs text-ink-2">Method: {r.method}</p>
        </Panel>
      )}
    </QueryState>
  );
}

function InterviewRow({ i }: { i: Rec }) {
  const set = useAct((status: string) => api.patch("/interviews/{interview_id}", { status }, { path: { interview_id: i.id } }), { success: "Interview updated." });
  return (
    <Strip as="li" tone={toneFor(i.status)}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="font-semibold">
            {i.round_name} <span className="font-normal text-ink-2">({humanize(i.round_type).toLowerCase()})</span>
          </p>
          <p className="text-sm">
            {fmtDateTime(i.scheduled_at, "No time set")}
            {i.scheduled_at ? ` (${relTime(i.scheduled_at)})` : ""}, {i.duration_min} minutes{i.platform ? `, ${humanize(i.platform)}` : ""}
            {((i.interviewers ?? []) as string[]).length ? `, with ${(i.interviewers as string[]).join(", ")}` : ""}
          </p>
          {i.meeting_url ? (
            <a href={i.meeting_url} target="_blank" rel="noreferrer noopener" className="text-sm">
              Meeting link
            </a>
          ) : null}
        </div>
        <label className="flex items-center gap-2 text-sm">
          <span className="text-ink-2">Status</span>
          <Select value={i.status} onChange={(e) => set.mutate(e.target.value)} className="h-9 w-40 text-sm" disabled={set.isPending} aria-label={`Status of ${i.round_name}`}>
            {["scheduled", "to_schedule", "completed", "cancelled", "no_show"].map((s) => (
              <option key={s} value={s}>
                {humanize(s)}
              </option>
            ))}
          </Select>
        </label>
      </div>
    </Strip>
  );
}

export function Overview({ ws }: { ws: Rec }) {
  const appId = ws.application_id as string;
  const refresh = useAct(() => api.post("/applications/{application_id}/workspace/refresh", undefined, { path: { application_id: appId } }), { success: "Preparation material rebuilt from the current posting, documents and facts." });
  const research = (ws.research ?? {}) as Rec;
  const gaps = (ws.skill_gaps ?? []) as Rec[];
  const platforms = Object.entries((ws.platforms ?? {}) as Record<string, Rec>);
  const lib = (ws.library_status ?? {}) as Rec;
  return (
    <>
      <Section title="Readiness">
        <Readiness appId={appId} />
      </Section>

      <Section title="Interview rounds">
        {((ws.interviews ?? []) as Rec[]).length ? (
          <ul className="mb-3 flex flex-col gap-2" data-testid="workspace-interviews">
            {((ws.interviews ?? []) as Rec[]).map((i) => (
              <InterviewRow key={i.id} i={i} />
            ))}
          </ul>
        ) : null}
        <Interviews appId={appId} showList={false} showWorkspaceLink={false} />
      </Section>

      <Section
        title="What this preparation is built from"
        actions={
          <Button onClick={() => refresh.mutate()} busy={refresh.isPending} data-testid="workspace-refresh">
            Rebuild from current material
          </Button>
        }
      >
        <Panel>
          <KeyValue
            columns={2}
            items={[
              ["Documents", <span key="d">{ws.documents?.label}</span>],
              ["Application stage", <Status key="s" value={ws.status} />],
              ["Employer", research.employer ?? ws.job?.employer],
              ["Industry", research.industry ? humanize(research.industry) : "Not known"],
              ["Technology named in the posting or by you", ((research.technology ?? []) as string[]).join(", ") || "None recorded"],
              ["Question library", lib.total ? `${lib.total} questions${lib.complete ? ", complete" : `, ${lib.remaining} still to build`}` : "Not built yet"],
            ]}
          />
          {research.notes ? <p className="mt-3 text-sm whitespace-pre-wrap">{research.notes}</p> : null}
          {((research.jd_changes ?? []) as unknown[]).length ? (
            <Notice tone="caution" className="mt-3" title="The posting changed after this workspace was built">
              {(research.jd_changes as unknown[]).map((c) => (typeof c === "string" ? c : JSON.stringify(c))).join("; ")}
            </Notice>
          ) : null}
          {((research.items ?? []) as Rec[]).length ? (
            <ul className="mt-3 list-disc pl-5 text-sm">
              {(research.items as Rec[]).map((it, i) => (
                <li key={i}>
                  {it.title ?? it.text ?? JSON.stringify(it)}
                  {it.source ? <span className="text-ink-2"> (source: {it.source})</span> : null}
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-3 text-sm text-ink-2">
              No employer research is recorded. Add what you know under <Link href="/inbox">CRM and inbox</Link>, Employers. Nothing is looked up or invented.
            </p>
          )}
        </Panel>
      </Section>

      <Section title="Gaps to prepare for" lead="Where the posting asks for something your verified facts do not show, or do not state.">
        {gaps.length === 0 ? (
          <p className="text-sm text-ink-2">No gap was found between the posting and your verified facts.</p>
        ) : (
          <ul className="flex flex-col gap-2" data-testid="skill-gaps">
            {gaps.map((g, i) => (
              <Strip as="li" key={i} tone={g.kind === "unknown" ? "caution" : "alert"}>
                <p className="text-sm">
                  <Badge tone={g.kind === "unknown" ? "caution" : "alert"}>{g.kind === "unknown" ? "Not stated" : humanize(g.kind)}</Badge> <span className="font-semibold">{humanize(g.dimension)}</span>: {g.gap}
                </p>
              </Strip>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Meeting platforms" lead="What live coaching can use on each platform, and whether it was tested against the real platform on this installation.">
        <div className="overflow-x-auto rounded-md border border-rule">
          <table className="w-full min-w-[36rem] text-left text-sm" data-testid="platforms">
            <thead className="bg-sunken/60 text-xs text-ink-2">
              <tr>
                <th className="px-3 py-2 font-semibold">Platform</th>
                <th className="px-3 py-2 font-semibold">Inputs you can use</th>
                <th className="px-3 py-2 font-semibold">Captions or transcript access</th>
                <th className="px-3 py-2 font-semibold">Tested</th>
              </tr>
            </thead>
            <tbody>
              {platforms.map(([k, p]) => (
                <tr key={k} className="border-t border-rule">
                  <th scope="row" className="px-3 py-2 font-semibold">{p.label}</th>
                  <td className="px-3 py-2">{((p.inputs ?? []) as string[]).map(humanize).join(", ")}</td>
                  <td className="px-3 py-2">{p.captions_api}</td>
                  <td className="px-3 py-2">{p.tested ? <Badge tone="terrain">Tested live</Badge> : <Badge tone="caution">Not tested live</Badge>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-ink-2">Typing or pasting the question always works and needs no access to the meeting.</p>
      </Section>

      <Section title="Messages about this application">
        {((ws.communications ?? []) as Rec[]).length === 0 ? (
          <p className="text-sm text-ink-2">No conversation is linked to this application.</p>
        ) : (
          <ul className="flex flex-col gap-1 text-sm">
            {((ws.communications ?? []) as Rec[]).map((c) => (
              <li key={c.thread_id}>
                <Link href="/inbox">{c.subject}</Link>
                <span className="text-ink-2">
                  {c.classification ? `, ${humanize(c.classification).toLowerCase()}` : ""}
                  {c.last_message_at ? `, ${relTime(c.last_message_at)}` : ""}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Cases you can speak about" lead="Verified cases you approved for interviews. Answers about your own experience come only from these and your verified facts.">
        {((ws.approved_cases ?? []) as Rec[]).length === 0 ? (
          <p className="text-sm text-ink-2">
            No verified case yet. Add and verify cases in <Link href="/profile?tab=cases">Profile and evidence</Link>. Until then, experience questions get a clearly labelled hypothetical approach.
          </p>
        ) : (
          <ul className="flex flex-col gap-1 text-sm" data-testid="approved-cases">
            {((ws.approved_cases ?? []) as Rec[]).map((c) => (
              <li key={c.id}>
                <span className="font-semibold">{c.title}</span>
                {c.industry ? <span className="text-ink-2">, {humanize(c.industry)}</span> : null} {c.redacted ? <Badge tone="caution">Names removed</Badge> : null}
              </li>
            ))}
          </ul>
        )}
      </Section>
      {lib.total ? (
        <Section title="Library coverage" lead={lib.note}>
          <div className="grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-3">
            {Object.entries((lib.coverage ?? {}) as Record<string, number>)
              .sort((a, b) => b[1] - a[1])
              .map(([k, v]) => (
                <div key={k}>
                  <p className="flex justify-between text-sm">
                    <span>{k}</span>
                    <span className="num text-ink-2">{v}</span>
                  </p>
                  <Meter value={v} max={Math.max(...Object.values((lib.coverage ?? {}) as Record<string, number>), 1)} label={`${k}: ${v} questions`} />
                </div>
              ))}
          </div>
          {((lib.missing_coverage ?? []) as string[]).length ? <p className="mt-2 text-sm text-caution">No question yet for: {(lib.missing_coverage as string[]).join(", ")}</p> : null}
        </Section>
      ) : null}
    </>
  );
}
