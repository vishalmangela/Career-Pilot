"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct, useGet } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { EmptyState, Notice, QueryState } from "@/components/ui/feedback";
import { Checkbox, Field, Input, Select } from "@/components/ui/form";
import { Meter, Panel, Section } from "@/components/ui/layout";
import { cn, fmtDate, fmtDateTime, fmtNumber, humanize, type Rec } from "@/lib/utils";

type Mode = "typed" | "mock" | "live";
const MODES: Array<{ key: Mode; title: string; text: string }> = [
  { key: "typed", title: "Typed questions", text: "Type or paste a question and get talking points, a short answer and detail. No audio." },
  { key: "mock", title: "Mock interview", text: "A timed round with an interviewer who asks follow-ups. Scored, with a practice plan at the end." },
  { key: "live", title: "Live coaching", text: "Help during a real conversation. Needs your explicit permission below, every time." },
];
const KEY = (appId: string) => `cp-sessions:${appId}`;

/** Sessions started in this browser tab. The API has no list of sessions, so this is only a way back to one you started here. */
export function rememberSession(appId: string, id: string, mode: string): void {
  try {
    const list = JSON.parse(window.sessionStorage.getItem(KEY(appId)) ?? "[]") as Array<{ id: string; mode: string; at: string }>;
    window.sessionStorage.setItem(KEY(appId), JSON.stringify([{ id, mode, at: new Date().toISOString() }, ...list.filter((x) => x.id !== id)].slice(0, 10)));
  } catch {
    /* storage unavailable: the session still opens */
  }
}

export function StartSession({ appId, platforms }: { appId: string; platforms: Record<string, Rec> }) {
  const router = useRouter();
  const meta = useGet<Rec>("/interview/meta", undefined, { staleTime: 600_000 });
  const speech = useGet<Rec>("/speech/engines");
  const [mode, setMode] = useState<Mode>("typed");
  const [f, setF] = useState({
    persona: "", language: "", spoken_language: "en-IN", answer_format: "", history_enabled: false, history_days: "7",
    consent_live_assistance: false, consent_other_participants_audio: false, platform: "teams", capture_source: "manual",
    interviewer_seniority: "senior", round_type: "mixed", round_minutes: "30", question_seconds: "150", probing: true,
  });
  const [recent, setRecent] = useState<Array<{ id: string; mode: string; at: string }>>([]);
  useEffect(() => {
    try {
      setRecent(JSON.parse(window.sessionStorage.getItem(KEY(appId)) ?? "[]"));
    } catch {
      setRecent([]);
    }
  }, [appId]);

  const start = useAct(
    () =>
      api.post<Rec>(
        "/applications/{application_id}/interview/sessions",
        {
          mode, persona: f.persona || null, language: f.language || null, answer_format: f.answer_format || null, history_enabled: f.history_enabled, history_days: Number(f.history_days) || 7,
          ...(mode === "live"
            ? { consent_live_assistance: f.consent_live_assistance, consent_other_participants_audio: f.consent_other_participants_audio, platform: f.platform, capture_source: f.capture_source, spoken_language: f.spoken_language }
            : {}),
          ...(mode === "mock" ? { interviewer_seniority: f.interviewer_seniority, round_type: f.round_type, round_minutes: Number(f.round_minutes) || 30, question_seconds: Number(f.question_seconds) || 150, probing: f.probing } : {}),
        },
        { path: { application_id: appId } },
      ),
    {
      onDone: (s) => {
        rememberSession(appId, s.id as string, mode);
        router.push(`/interviews/session/${s.id}`);
      },
    },
  );
  const audio = f.capture_source === "microphone" || f.capture_source === "meeting_audio";
  const usable = ((speech.data?.usable ?? []) as unknown[]).length;
  const blocked = mode === "live" && (!f.consent_live_assistance || (f.capture_source === "meeting_audio" && !f.consent_other_participants_audio));
  const inputs = ((platforms[f.platform]?.inputs ?? ["manual", "pasted_captions", "microphone", "meeting_audio"]) as string[]).filter((x) => ["manual", "pasted_captions", "microphone", "meeting_audio"].includes(x));

  return (
    <Section title="Start a session">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          start.mutate();
        }}
        data-testid="session-form"
      >
        <fieldset>
          <legend className="sr-only">Kind of session</legend>
          <div className="grid gap-3 md:grid-cols-3">
            {MODES.map((m) => (
              <label key={m.key} className={cn("flex cursor-pointer gap-3 rounded-md border bg-surface p-3", mode === m.key ? "border-airway ring-1 ring-airway" : "border-rule")}>
                <input type="radio" name="mode" value={m.key} checked={mode === m.key} onChange={() => setMode(m.key)} className="mt-1 h-4 w-4 accent-(--airway)" data-testid={`mode-${m.key}`} />
                <span>
                  <span className="block font-semibold">{m.title}</span>
                  <span className="block text-sm text-ink-2">{m.text}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>

        <Panel className="mt-4">
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Field label="Answer as">
              {(p) => (
                <Select {...p} value={f.persona} onChange={(e) => setF({ ...f, persona: e.target.value })}>
                  <option value="">Chosen from the role</option>
                  {((meta.data?.personas ?? []) as Rec[]).map((x) => (
                    <option key={x.key} value={x.key}>
                      {humanize(x.key)}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Answer language">
              {(p) => (
                <Select {...p} value={f.language} onChange={(e) => setF({ ...f, language: e.target.value })} data-testid="session-language">
                  <option value="">From your preferences</option>
                  {((meta.data?.languages ?? []) as Rec[]).map((x) => (
                    <option key={x.key} value={x.key}>
                      {x.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Answer format">
              {(p) => (
                <Select {...p} value={f.answer_format} onChange={(e) => setF({ ...f, answer_format: e.target.value })} data-testid="session-format">
                  <option value="">Chosen for each question</option>
                  {((meta.data?.formats ?? []) as Rec[]).map((x) => (
                    <option key={x.key} value={x.key}>
                      {x.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            {mode === "live" ? (
              <Field label="Language spoken in the interview">
                {(p) => (
                  <Select {...p} value={f.spoken_language} onChange={(e) => setF({ ...f, spoken_language: e.target.value })} data-testid="session-spoken">
                    <option value="en-IN">English (India)</option>
                    <option value="en">English</option>
                    <option value="hi">Hindi</option>
                    <option value="mr">Marathi</option>
                    <option value="hinglish">Hinglish</option>
                  </Select>
                )}
              </Field>
            ) : null}
          </div>

          {mode === "mock" ? (
            <div className="mt-4 grid gap-4 border-t border-rule pt-4 sm:grid-cols-2 lg:grid-cols-4">
              <Field label="Interviewer">
                {(p) => (
                  <Select {...p} value={f.interviewer_seniority} onChange={(e) => setF({ ...f, interviewer_seniority: e.target.value })} data-testid="mock-seniority">
                    {["peer", "senior", "director", "executive"].map((x) => (
                      <option key={x} value={x}>
                        {humanize(x)}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Round">
                {(p) => (
                  <Select {...p} value={f.round_type} onChange={(e) => setF({ ...f, round_type: e.target.value })} data-testid="mock-round">
                    {["mixed", "technical", "leadership", "behavioral", "hr", "executive"].map((x) => (
                      <option key={x} value={x}>
                        {humanize(x)}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Round length, minutes" hint="5 to 120.">
                {(p) => <Input {...p} inputMode="numeric" value={f.round_minutes} onChange={(e) => setF({ ...f, round_minutes: e.target.value })} data-testid="mock-minutes" />}
              </Field>
              <Field label="Time per question, seconds" hint="30 to 600.">
                {(p) => <Input {...p} inputMode="numeric" value={f.question_seconds} onChange={(e) => setF({ ...f, question_seconds: e.target.value })} />}
              </Field>
              <Checkbox className="sm:col-span-2" label="Ask probing follow-ups" hint="The interviewer follows up on what your answer left out." checked={f.probing} onChange={(e) => setF({ ...f, probing: e.target.checked })} />
            </div>
          ) : null}

          {mode === "live" ? (
            <div className="mt-4 flex flex-col gap-4 border-t border-rule pt-4" data-testid="live-consent">
              <Notice tone="caution" title="Before you use live coaching">
                Check the employer&apos;s interview rules first. This panel is an ordinary window: if you share your screen or that window, other participants see it. Capture is always shown, and you can pause or stop at any moment.
              </Notice>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Platform">
                  {(p) => (
                    <Select {...p} value={f.platform} onChange={(e) => setF({ ...f, platform: e.target.value })} data-testid="live-platform">
                      {Object.entries(platforms).map(([k, v]) => (
                        <option key={k} value={k}>
                          {v.label}
                          {v.tested ? "" : " (not tested live)"}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
                <Field label="What the session may listen to" hint={platforms[f.platform]?.captions_api ? `Captions on this platform: ${platforms[f.platform].captions_api}.` : undefined}>
                  {(p) => (
                    <Select {...p} value={f.capture_source} onChange={(e) => setF({ ...f, capture_source: e.target.value })} data-testid="live-source">
                      {inputs.map((x) => (
                        <option key={x} value={x}>
                          {x === "manual" ? "Nothing. I type the questions" : x === "pasted_captions" ? "Captions I paste" : x === "microphone" ? "My microphone" : "Meeting audio I share from a tab or screen"}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
              </div>
              {audio && speech.data && usable === 0 ? (
                <Notice tone="alert" title="No speech engine is usable on this installation">
                  Audio would be captured but could not be turned into text. Set up an engine under <Link href="/providers">Providers</Link>, or choose typed questions or pasted captions.
                </Notice>
              ) : null}
              <Checkbox
                label="I permit live assistance for this session"
                hint="Recorded with the session. Without it the session does not start."
                checked={f.consent_live_assistance}
                onChange={(e) => setF({ ...f, consent_live_assistance: e.target.checked })}
                data-testid="consent-live"
              />
              <Checkbox
                label="I permit processing of other participants' audio, and I have their permission where the law or the employer's rules require it"
                hint="Needed only for meeting audio. Your own microphone and typed input do not need it."
                checked={f.consent_other_participants_audio}
                onChange={(e) => setF({ ...f, consent_other_participants_audio: e.target.checked })}
                disabled={f.capture_source !== "meeting_audio"}
                data-testid="consent-participants"
              />
            </div>
          ) : null}

          <div className="mt-4 flex flex-col gap-3 border-t border-rule pt-4">
            <Checkbox
              label="Keep an encrypted history of this session"
              hint="Off by default: nothing said in a session is stored, not in logs, caches or traces. If you switch it on, the turns are encrypted, expire on their own and can be deleted at any time."
              checked={f.history_enabled}
              onChange={(e) => setF({ ...f, history_enabled: e.target.checked })}
              data-testid="session-history"
            />
            {f.history_enabled ? (
              <Field label="Delete the history after, days" hint="1 to 90." className="w-56">
                {(p) => <Input {...p} inputMode="numeric" value={f.history_days} onChange={(e) => setF({ ...f, history_days: e.target.value })} />}
              </Field>
            ) : null}
          </div>
        </Panel>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <Button type="submit" variant="primary" size="lg" busy={start.isPending} disabled={blocked} data-testid="session-start">
            {mode === "typed" ? "Start typed session" : mode === "mock" ? "Start mock interview" : "Start live coaching"}
          </Button>
          {blocked ? <p className="text-sm text-ink-2" data-testid="consent-needed">Tick the permission{f.capture_source === "meeting_audio" ? "s" : ""} above to start.</p> : null}
        </div>
      </form>
      {recent.length ? (
        <div className="mt-6">
          <h3 className="mb-1 text-base">Sessions started in this tab</h3>
          <ul className="flex flex-col gap-1 text-sm">
            {recent.map((r) => (
              <li key={r.id}>
                <Link href={`/interviews/session/${r.id}`}>{humanize(r.mode)} session</Link> <span className="text-ink-2">started {fmtDateTime(r.at)}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </Section>
  );
}

export function FeedbackReport({ fb }: { fb: Rec }) {
  const scores = (fb.scores ?? {}) as Record<string, number | null>;
  const report = (fb.report ?? {}) as Rec;
  const plan = (fb.plan ?? {}) as Rec;
  return (
    <Panel data-testid="feedback-report">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-lg">
          <span className="num">{fmtNumber(fb.overall, 0)}</span> of 100, {humanize(report.readiness ?? "not rated").toLowerCase()}
        </h3>
        <p className="text-sm text-ink-2">
          {fmtDateTime(fb.created_at)}, {report.answered ?? report.sample_size ?? 0} answer{(report.answered ?? 0) === 1 ? "" : "s"} scored{report.skipped ? `, ${report.skipped} skipped` : ""}
        </p>
      </div>
      {(report.sample_size ?? 0) < 5 ? (
        <Notice tone="caution" className="mt-2" title={`Small sample: ${report.sample_size ?? 0} answer${report.sample_size === 1 ? "" : "s"}`}>
          Treat these numbers as a rough indication. They become steadier after a longer round.
        </Notice>
      ) : null}
      <div className="mt-3 grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-4">
        {Object.entries(scores).map(([k, v]) => (
          <div key={k}>
            <p className="flex justify-between text-sm">
              <span>{humanize(k)}</span>
              <span className="num text-ink-2">{v === null || v === undefined ? "not assessed" : fmtNumber(v, 0)}</span>
            </p>
            {v === null || v === undefined ? <div className="h-2 rounded-full bg-sunken" /> : <Meter value={v} max={100} label={`${humanize(k)} ${fmtNumber(v, 0)} of 100`} tone={v >= 70 ? "terrain" : v >= 50 ? "caution" : "alert"} />}
          </div>
        ))}
      </div>
      {((report.advice ?? []) as Rec[]).length ? (
        <div className="mt-4">
          <h4 className="font-display font-semibold">What to work on</h4>
          <ul className="mt-1 list-disc pl-5 text-sm">
            {(report.advice as Rec[]).map((a, i) => (
              <li key={i}>
                <span className="font-semibold">{humanize(a.dimension)}</span> ({fmtNumber(a.score, 0)}): {a.advice}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {((fb.missing_topics ?? []) as string[]).length ? <p className="mt-3 text-sm">Topics your answers left out: {(fb.missing_topics as string[]).join(", ")}.</p> : null}
      {((report.strengths ?? []) as string[]).length ? <p className="mt-1 text-sm">Strongest: {(report.strengths as string[]).map((x) => humanize(x).toLowerCase()).join(", ")}.</p> : null}
      {((fb.evidence ?? []) as Rec[]).length ? (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-semibold">Evidence for each answer</summary>
          <ul className="mt-2 flex flex-col gap-2 text-sm">
            {(fb.evidence as Rec[]).map((e, i) => (
              <li key={i} className="rounded-sm border border-rule p-2">
                <p>
                  <span className="font-semibold">Answer {e.answer ?? i + 1}</span>, {humanize(e.topic ?? "general").toLowerCase()}: {fmtNumber(e.overall, 0)} of 100
                </p>
                <p className="text-ink-2">
                  {e.metrics?.word_count ?? "?"} words in {fmtNumber(e.metrics?.seconds, 0)} s{e.metrics?.wpm ? `, ${e.metrics.wpm} words a minute` : ""}, {e.metrics?.fillers ?? 0} fillers, {e.metrics?.hedges ?? 0} hedges
                </p>
                {((e.notes ?? []) as string[]).length ? <p>{(e.notes as string[]).join(" ")}</p> : null}
                {((e.covered ?? []) as string[]).length ? <p className="text-terrain">Covered: {(e.covered as string[]).join(", ")}</p> : null}
                {((e.missing ?? []) as string[]).length ? <p className="text-caution">Missing: {(e.missing as string[]).join(", ")}</p> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {plan.next_session ? (
        <p className="mt-3 text-sm">
          Next session suggested on {fmtDate(plan.next_session.suggested_on)}, focus on {((plan.next_session.focus ?? []) as string[]).map((x) => humanize(x).toLowerCase()).join(", ") || "a mixed round"}. Daily practice target: {plan.daily_minutes_target} minutes, {((plan.items ?? []) as unknown[]).length} items planned.
        </p>
      ) : null}
      <p className="mt-3 text-xs text-ink-2">Method: {report.method}</p>
    </Panel>
  );
}

export function Feedback({ appId }: { appId: string }) {
  const q = useGet<Rec>("/applications/{application_id}/feedback", { path: { application_id: appId } });
  return (
    <Section title="Feedback" lead="Scores are computed from the answers you gave. They are practice indicators, not a prediction of the interview outcome.">
      <QueryState query={q} what="Feedback" isEmpty={(d) => (d.items as Rec[]).length === 0} empty={<EmptyState title="No feedback yet">Finish a mock interview to get a scored report with evidence and a practice plan.</EmptyState>}>
        {(d) => (
          <div className="flex flex-col gap-4" data-testid="feedback-list">
            {[...(d.items as Rec[])].reverse().map((fb) => (
              <FeedbackReport key={fb.id} fb={fb} />
            ))}
          </div>
        )}
      </QueryState>
    </Section>
  );
}

