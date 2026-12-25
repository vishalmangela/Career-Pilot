"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Badge, Notice } from "@/components/ui/feedback";
import { Field, Textarea } from "@/components/ui/form";
import { Meter, Panel } from "@/components/ui/layout";
import { fmtNumber, humanize, type Rec } from "@/lib/utils";
import { FeedbackReport } from "./sessions";

function clock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** A timed mock round: the interviewer asks, you answer, each answer is scored, and the round ends in a report. */
export function MockRunner({ session, onChanged }: { session: Rec; onChanged: () => void }) {
  const id = session.id as string;
  const path = { path: { session_id: id } };
  const [question, setQuestion] = useState<Rec | null>(null);
  const [round, setRound] = useState<{ remaining: number | null; done: string | null }>({ remaining: null, done: null });
  const [answer, setAnswer] = useState("");
  const [result, setResult] = useState<Rec | null>(null);
  const [report, setReport] = useState<Rec | null>(null);
  const [spent, setSpent] = useState(0);
  const shownAt = useRef<number>(0);
  const status = session.status as string;

  const take = useCallback((q: Rec | null) => {
    setQuestion(q);
    setAnswer("");
    shownAt.current = performance.now();
    setSpent(0);
  }, []);

  const next = useAct(() => api.post<Rec>("/interview/sessions/{session_id}/mock/next", undefined, path), {
    invalidate: false,
    onDone: (r) => {
      setResult(null);
      if (r.done) {
        take(null);
        setRound({ remaining: 0, done: r.reason === "time" ? "The time for this round is used up." : "There are no more questions for this round." });
      } else if (r.question) {
        take(r.question as Rec);
        setRound({ remaining: (r.remaining_s as number) ?? null, done: null });
      }
    },
  });
  const submit = useAct((skipped: boolean) => api.post<Rec>("/interview/sessions/{session_id}/mock/answer", { answer: skipped ? "" : answer, duration_s: Math.round((performance.now() - shownAt.current) / 100) / 10, skipped }, path), {
    invalidate: false,
    onDone: (r) => {
      if (r.accepted === false) return;
      setResult(r);
      setRound((x) => ({ ...x, remaining: (r.remaining_s as number) ?? x.remaining }));
      take((r.follow_up as Rec) ?? null);
    },
  });
  const finish = useAct(() => api.post<Rec>("/interview/sessions/{session_id}/finish", undefined, path), {
    success: "Round finished.",
    onDone: (r) => {
      setReport(r);
      onChanged();
    },
  });
  const setState = useAct((action: "pause" | "resume") => api.post("/interview/sessions/{session_id}/state", { action }, path), { onDone: onChanged });

  // ask for the first question when an active round opens with nothing on screen
  const started = useRef(false);
  useEffect(() => {
    if (status === "active" && !started.current) {
      started.current = true;
      next.mutate();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status]);

  useEffect(() => {
    if (!question || status !== "active") return;
    const t = setInterval(() => setSpent((performance.now() - shownAt.current) / 1000), 500);
    return () => clearInterval(t);
  }, [question, status]);

  const limit = Number(question?.time_limit_s ?? session.config?.question_seconds ?? 150);
  const over = spent > limit;
  const ev = (result?.evaluation ?? null) as Rec | null;

  if (report && "overall" in report) {
    return (
      <div className="flex flex-col gap-4" data-testid="mock-report">
        <Notice tone="terrain" title="Round finished">
          Your report and practice plan are also on the <Link href={`/interviews/${session.application_id}`}>preparation workspace</Link>.
        </Notice>
        <FeedbackReport fb={report} />
      </div>
    );
  }
  if (status === "ended") {
    return (
      <Notice title="This mock interview has ended">
        {report ? "No answer was scored, so there is no report. " : ""}Reports are on the <Link href={`/interviews/${session.application_id}`}>preparation workspace</Link>, under Feedback.
      </Notice>
    );
  }

  return (
    <div className="flex flex-col gap-4" data-testid="mock-runner" data-status={status}>
      <div className="flex flex-wrap items-center gap-3">
        <Badge tone={status === "active" ? "terrain" : "caution"}>{status === "active" ? "In progress" : humanize(status)}</Badge>
        <span className="text-sm text-ink-2">
          {humanize(session.config?.round_type ?? "mixed")} round with a {humanize(session.config?.interviewer_seniority ?? "senior").toLowerCase()} interviewer, {session.config?.round_minutes} minutes
          {round.remaining !== null ? `, ${clock(round.remaining)} left` : ""}. {session.storage}.
        </span>
        <span className="ml-auto flex gap-2">
          {status === "paused" ? (
            <Button size="sm" variant="primary" onClick={() => setState.mutate("resume")} busy={setState.isPending} data-testid="mock-resume">
              Resume
            </Button>
          ) : (
            <Button size="sm" onClick={() => setState.mutate("pause")} busy={setState.isPending} data-testid="mock-pause">
              Pause
            </Button>
          )}
          <Button size="sm" variant="stop" onClick={() => finish.mutate()} busy={finish.isPending} data-testid="mock-finish">
            Finish and score
          </Button>
        </span>
      </div>

      {status === "paused" ? <Notice tone="caution" title="Paused">The clock for the question is stopped on your screen. Resume to continue.</Notice> : null}

      {ev ? (
        <Panel data-testid="mock-evaluation">
          <h3 className="text-base">
            Last answer: <span className="num">{fmtNumber(ev.overall, 0)}</span> of 100
          </h3>
          <div className="mt-2 grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-4">
            {Object.entries((ev.scores ?? {}) as Record<string, number | null>).map(([k, v]) => (
              <div key={k}>
                <p className="flex justify-between text-sm">
                  <span>{humanize(k)}</span>
                  <span className="num text-ink-2">{v === null || v === undefined ? "not assessed" : fmtNumber(v, 0)}</span>
                </p>
                {v === null || v === undefined ? <div className="h-2 rounded-full bg-sunken" /> : <Meter value={v} max={100} label={`${humanize(k)} ${fmtNumber(v, 0)} of 100`} tone={v >= 70 ? "terrain" : v >= 50 ? "caution" : "alert"} />}
              </div>
            ))}
          </div>
          {((ev.notes ?? []) as string[]).length ? <p className="mt-2 text-sm">{(ev.notes as string[]).join(" ")}</p> : null}
          {((ev.covered ?? []) as string[]).length ? <p className="mt-1 text-sm text-terrain">Covered: {(ev.covered as string[]).join(", ")}</p> : null}
          {((ev.missing ?? []) as string[]).length ? <p className="mt-1 text-sm text-caution">Left out: {(ev.missing as string[]).join(", ")}</p> : null}
          {((result?.unsupported_claims ?? []) as unknown[]).length ? (
            <Notice tone="alert" className="mt-2" title="Your answer made personal claims that your verified facts do not support">
              {(result?.unsupported_claims as unknown[]).map((c) => (typeof c === "string" ? c : ((c as Rec).text ?? JSON.stringify(c)))).join("; ")}
            </Notice>
          ) : null}
          {((result?.contradictions ?? []) as unknown[]).length ? (
            <Notice tone="caution" className="mt-2" title="This contradicts something you said earlier in the round">
              {(result?.contradictions as Rec[]).map((c) => Object.values(c).join(": ")).join("; ")}
            </Notice>
          ) : null}
        </Panel>
      ) : null}

      {round.done ? (
        <Notice title={round.done} action={<Button variant="primary" onClick={() => finish.mutate()} busy={finish.isPending}>Finish and score</Button>}>
          Finish the round to get your report and practice plan.
        </Notice>
      ) : question ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit.mutate(false);
          }}
          className="flex flex-col gap-3"
        >
          <Panel>
            <p className="flex flex-wrap items-center gap-2 text-xs text-ink-2">
              <Badge tone={question.kind === "probe" ? "clearance" : "neutral"}>{question.kind === "probe" ? "Follow-up" : `Question ${question.index}`}</Badge>
              {humanize(question.category)}, {question.label}
            </p>
            <p className="mt-2 text-xl font-semibold" data-testid="mock-question">
              {question.text}
            </p>
            <p className={over ? "mt-2 text-sm font-semibold text-alert" : "mt-2 text-sm text-ink-2"} role="timer" data-testid="mock-timer">
              {clock(spent)} of {clock(limit)}
              {over ? ". Over the time for this question." : ""}
            </p>
          </Panel>
          <Field label="Your answer" hint="Answer as you would say it. It is scored and, unless you switched history on, not stored.">
            {(p) => <Textarea {...p} rows={7} value={answer} onChange={(e) => setAnswer(e.target.value)} disabled={status !== "active"} data-testid="mock-answer" />}
          </Field>
          <div className="flex flex-wrap justify-end gap-2">
            <Button onClick={() => submit.mutate(true)} disabled={status !== "active"} busy={submit.isPending && submit.variables === true} data-testid="mock-skip">
              Skip this question
            </Button>
            <Button type="submit" variant="primary" disabled={status !== "active" || !answer.trim()} busy={submit.isPending && submit.variables === false} data-testid="mock-submit">
              Submit answer
            </Button>
          </div>
        </form>
      ) : (
        <div>
          <Button variant="primary" onClick={() => next.mutate()} busy={next.isPending} disabled={status !== "active"} data-testid="mock-next">
            Next question
          </Button>
        </div>
      )}
    </div>
  );
}
