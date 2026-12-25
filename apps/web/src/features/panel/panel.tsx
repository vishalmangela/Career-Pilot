"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Badge, ErrorState, Notice, Skeleton } from "@/components/ui/feedback";
import { Checkbox, Field, Select, Textarea } from "@/components/ui/form";
import { useTheme } from "@/components/providers";
import { cn, fmtMs, humanize, type Rec } from "@/lib/utils";
import { ListenControls } from "./listen";
import { providerText, SOURCE_TEXT, type AnswerView, type Turn } from "./stream";
import { useInterviewSession } from "./use-session";

export const FONT_SIZES = [14, 16, 18, 20, 22, 24];
export const FONT_KEY = "cp-panel-font";
export const SHORTCUTS_KEY = "cp-panel-shortcuts";

export const SHORTCUTS: Array<{ keys: string; does: string }> = [
  { keys: "/", does: "Go to the question box" },
  { keys: "Ctrl + Enter", does: "Answer the question in the box" },
  { keys: "P", does: "Pause, or resume when paused" },
  { keys: "Shift + S", does: "Stop the session" },
  { keys: "R", does: "Regenerate the answer" },
  { keys: "S", does: "Simplify the answer" },
  { keys: "E", does: "Expand the answer" },
  { keys: "C", does: "Clear the panel" },
  { keys: "+ and -", does: "Larger or smaller text" },
  { keys: "T", does: "Switch between light and dark" },
  { keys: "?", does: "Show this list" },
  { keys: "Esc", does: "Leave the question box" },
];

/** What the panel can be asked to do, by a key or by the window that hosts it. */
export type PanelAction = "focus" | "pause" | "stop" | "regenerate" | "simplify" | "expand" | "clear" | "larger" | "smaller" | "theme" | "help";
const PANEL_ACTIONS: readonly string[] = ["focus", "pause", "stop", "regenerate", "simplify", "expand", "clear", "larger", "smaller", "theme", "help"];
/**
 * A host window (the desktop companion, for its global shortcuts) asks for an action with
 * `window.dispatchEvent(new CustomEvent(PANEL_ACTION_EVENT, { detail: "pause" }))`.
 * These are deliberate key combinations, so they also work when single-key shortcuts are switched off.
 */
export const PANEL_ACTION_EVENT = "cp-panel-action";

const KEY_ACTIONS: Record<string, PanelAction> = {
  "/": "focus", p: "pause", P: "pause", S: "stop", r: "regenerate", R: "regenerate", s: "simplify", e: "expand", E: "expand", c: "clear", C: "clear",
  "+": "larger", "=": "larger", "-": "smaller", _: "smaller", t: "theme", T: "theme", "?": "help",
};

const LATENCY_NAMES: Record<string, string> = { partial_transcript: "Speech to text", detection: "Question found", first_token: "First words", concise: "Short answer", expanded: "Full answer", transcription: "Speech engine" };

function CaptureIndicator({ audioOn, source, live, status, indicator }: { audioOn: boolean; source: string | null; live: boolean; status: string; indicator: string }) {
  const state = audioOn ? "audio" : live && status === "active" ? "active" : "off";
  return (
    <p
      role="status"
      data-testid="capture-indicator"
      data-capture={state}
      className={cn(
        "flex items-center gap-2 rounded-sm border px-2 py-1 text-[0.875em] font-semibold",
        state === "audio" ? "border-alert bg-alert/10 text-alert" : state === "active" ? "border-clearance bg-clearance/10 text-clearance" : "border-rule bg-sunken/60 text-ink-2",
      )}
    >
      <span aria-hidden className={cn("h-2.5 w-2.5 shrink-0 rounded-full", state === "audio" ? "bg-alert motion-safe:animate-pulse" : state === "active" ? "bg-clearance" : "bg-ink-2/50")} />
      {audioOn ? `Capturing audio now from ${source === "meeting_audio" ? "the shared tab or screen" : "the microphone"}` : `${indicator}. No audio is being captured.`}
    </p>
  );
}

function Answer({ a, onAsk, canAsk }: { a: AnswerView; onAsk: (q: string) => void; canAsk: boolean }) {
  return (
    <div className="flex flex-col gap-3" data-testid="answer">
      {a.question ? (
        <p className="text-[0.875em] text-ink-2">
          Answering: <span className="text-ink">{a.question}</span>
        </p>
      ) : null}
      {a.points.length ? (
        <ul className="list-disc pl-5" data-testid="answer-points" aria-label="Talking points">
          {a.points.map((p, i) => (
            <li key={i}>{p}</li>
          ))}
        </ul>
      ) : null}
      {a.summary ? (
        <div>
          <p className="whitespace-pre-wrap" data-testid="answer-text">
            {a.summary}
          </p>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-[0.8em] text-ink-2">
            {a.format ? <Badge>{humanize(a.format)}</Badge> : null}
            {a.wordCount !== null ? `${a.wordCount} words` : null}
            {a.withinLimits === false ? <Badge tone="caution">Outside the word range for this format</Badge> : null}
            {a.labels.map((l) => (
              <Badge key={l} tone="caution">
                {l}
              </Badge>
            ))}
          </p>
        </div>
      ) : null}
      {a.expanded.length ? (
        <details open className="rounded-sm border border-rule p-2">
          <summary className="cursor-pointer font-semibold">More detail</summary>
          <p className="mt-1 whitespace-pre-wrap" data-testid="answer-expanded">
            {a.expanded.join(" ")}
          </p>
        </details>
      ) : null}
      {a.diagram ? <pre className="overflow-auto rounded-sm bg-sunken/60 p-2 text-[0.8em]" aria-label="Diagram">{a.diagram}</pre> : null}
      {a.done ? (
        <p className="text-[0.875em]" data-testid="answer-source">
          <span className="font-semibold">{SOURCE_TEXT[a.source ?? ""] ?? humanize(a.source ?? "unknown")}.</span> {a.uncertainty}
          {a.removedClaims ? ` ${a.removedClaims} unsupported personal claim(s) were removed.` : ""}
          {a.languageSupport === "framing_only" ? " Only the framing is translated; technical content stays in English." : ""}
        </p>
      ) : null}
      {a.contradictions.length ? (
        <Notice tone="caution" title="This may contradict something said earlier in the session">
          {a.contradictions.map((c) => Object.values(c).join(": ")).join("; ")}
        </Notice>
      ) : null}
      {a.keywords.length ? (
        <div data-testid="answer-keywords">
          <h4 className="text-[0.875em] font-semibold">Keywords</h4>
          <p className="mt-1 flex flex-wrap gap-1.5">
            {a.keywords.map((k) => (
              <Badge key={k} tone="airway">
                {k}
              </Badge>
            ))}
          </p>
        </div>
      ) : null}
      {a.caseInfo ? (
        <div className="rounded-sm border border-rule p-2" data-testid="answer-case">
          <h4 className="text-[0.875em] font-semibold">Case: {String(a.caseInfo.title ?? "verified case")}</h4>
          <dl className="mt-1 grid gap-x-3 gap-y-1 text-[0.875em] sm:grid-cols-[auto_1fr]">
            {Object.entries(a.caseInfo)
              .filter(([k, v]) => k !== "id" && k !== "title" && (typeof v === "string" || typeof v === "number") && String(v).length > 0)
              .map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-ink-2">{humanize(k)}</dt>
                  <dd>{String(v)}</dd>
                </div>
              ))}
          </dl>
        </div>
      ) : null}
      {a.followUps.length ? (
        <div data-testid="answer-followups">
          <h4 className="text-[0.875em] font-semibold">Likely follow-ups</h4>
          <ul className="mt-1 flex flex-col gap-1">
            {a.followUps.map((f) => (
              <li key={f}>
                <button type="button" className="text-left text-airway hover:underline disabled:text-ink-2 disabled:no-underline" disabled={!canAsk} onClick={() => onAsk(f)}>
                  {f}
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {a.references.length ? (
        <p className="text-[0.8em] text-ink-2">Sources: {a.references.map((r) => r.title ?? r.name ?? r.url ?? "reference").join("; ")}</p>
      ) : null}
    </div>
  );
}

function Previous({ turns }: { turns: Turn[] }) {
  if (turns.length === 0) return <p className="text-[0.875em] text-ink-2">Earlier questions of this session appear here. They are kept in this window only.</p>;
  return (
    <ol className="flex flex-col gap-1" data-testid="previous-turns">
      {turns.map((t, i) => (
        <li key={`${t.generation}-${i}`}>
          <details className="rounded-sm border border-rule px-2 py-1">
            <summary className="cursor-pointer">{t.answers[0]?.question || t.asked}</summary>
            <p className="mt-1 text-[0.875em] whitespace-pre-wrap">{t.answers.map((a) => a.summary).filter(Boolean).join("\n\n") || "No answer was shown."}</p>
          </details>
        </li>
      ))}
    </ol>
  );
}

/**
 * The interview panel: one session's question, answer and controls. Used by the web session page and,
 * unchanged, by the desktop companion window. It has no hidden mode: the capture indicator is always in
 * view, and the panel is an ordinary window that other participants see if you share it.
 */
export function InterviewPanel({ sessionId, header, compact = false }: { sessionId: string; header?: ReactNode; compact?: boolean }) {
  const s = useInterviewSession(sessionId);
  const theme = useTheme();
  const [question, setQuestion] = useState("");
  const [font, setFont] = useState(16);
  const [keysOn, setKeysOn] = useState(true);
  const [help, setHelp] = useState(false);
  const box = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const saved = Number(window.localStorage.getItem(FONT_KEY));
    if (FONT_SIZES.includes(saved)) setFont(saved);
    setKeysOn(window.localStorage.getItem(SHORTCUTS_KEY) !== "off");
  }, []);

  const changeFont = useCallback((step: number) => {
    setFont((f) => {
      const next = FONT_SIZES[Math.max(0, Math.min(FONT_SIZES.length - 1, FONT_SIZES.indexOf(f) + step))] ?? f;
      window.localStorage.setItem(FONT_KEY, String(next));
      return next;
    });
  }, []);

  const active = s.status === "active";
  const current = s.turn;
  const first = current?.answers[0] ?? null;
  const lastAsked = current?.answers[0]?.question || current?.asked || "";
  const working = current?.state === "waiting" || current?.state === "streaming";

  const submit = useCallback(() => {
    if (!question.trim() || !active) return;
    void s.ask(question);
    setQuestion("");
  }, [active, question, s]);

  const redo = useCallback(
    (action: "regenerate" | "simplify" | "expand") => {
      if (lastAsked && active) void s.ask(lastAsked, action);
    },
    [active, lastAsked, s],
  );

  const act = useCallback(
    (action: PanelAction) => {
      switch (action) {
        case "focus": return box.current?.focus();
        case "pause": return void (s.status === "paused" ? s.resume() : s.status === "active" ? s.pause() : undefined);
        case "stop": return void (s.status !== "ended" ? s.stop() : undefined);
        case "regenerate": case "simplify": case "expand": return redo(action);
        case "clear": return void (s.status !== "ended" ? s.clear() : undefined);
        case "larger": return changeFont(1);
        case "smaller": return changeFont(-1);
        case "theme": return theme.setChoice(theme.resolved === "dark" ? "light" : "dark");
        case "help": return setHelp(true);
        default: return undefined;
      }
    },
    [changeFont, redo, s, theme],
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      const typing = !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
      if (typing) {
        if (e.key === "Escape") el.blur();
        return;
      }
      if (!keysOn || e.ctrlKey || e.metaKey || e.altKey || document.querySelector('[role="dialog"]')) return;
      const action = KEY_ACTIONS[e.key];
      if (!action) return;
      e.preventDefault();
      act(action);
    };
    const onHost = (e: Event) => {
      const action = (e as CustomEvent<unknown>).detail;
      if (typeof action === "string" && PANEL_ACTIONS.includes(action)) act(action as PanelAction);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener(PANEL_ACTION_EVENT, onHost);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener(PANEL_ACTION_EVENT, onHost);
    };
  }, [act, keysOn]);

  if (s.session.isPending) return <Skeleton lines={6} />;
  if (s.session.isError || !s.data) return <ErrorState error={s.session.error} onRetry={() => void s.session.refetch()} what="This session" />;

  const d = s.data as Rec;
  const live = d.mode === "live";
  const formats = (s.meta.data?.formats ?? []) as Rec[];
  const languages = (s.meta.data?.languages ?? []) as Rec[];
  const personas = (s.meta.data?.personas ?? []) as Rec[];
  const latency = current?.latency ?? null;
  const report = (d.latency ?? {}) as Record<string, Rec>;
  const connText = !s.conn.online ? "Offline" : s.conn.reachable === false ? "Server unreachable" : s.conn.reachable ? `Connected, ${fmtMs(s.conn.roundTripMs)} round trip` : "Checking";

  return (
    <section aria-label="Interview panel" data-testid="interview-panel" data-status={s.status} data-font={font} className="flex min-w-0 flex-col gap-3" style={{ fontSize: `${font}px` }}>
      <div className="sticky top-0 z-10 flex flex-col gap-2 border-b border-rule bg-paper pb-2">
        {header}
        <CaptureIndicator audioOn={s.listening.on} source={s.listening.source} live={live} status={s.status} indicator={String(d.capture?.indicator ?? "Capture is off")} />
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={s.status === "active" ? "terrain" : s.status === "paused" ? "caution" : "neutral"} className="text-[0.8em]">
            <span data-testid="session-status">{s.status === "active" ? "Active" : s.status === "paused" ? "Paused" : s.status === "ended" ? "Ended" : humanize(s.status)}</span>
          </Badge>
          <span className="text-[0.8em] text-ink-2">{humanize(d.mode)} session. {d.storage}.</span>
          <span className="ml-auto flex flex-wrap gap-2">
            {s.status === "paused" ? (
              <Button size="sm" variant="primary" onClick={() => void s.resume()} busy={s.busy === "resume"} data-testid="panel-resume">
                Resume
              </Button>
            ) : (
              <Button size="sm" onClick={() => void s.pause()} disabled={s.status !== "active"} busy={s.busy === "pause"} data-testid="panel-pause">
                Pause
              </Button>
            )}
            <Button size="sm" variant="stop" onClick={() => void s.stop()} disabled={s.status === "ended"} busy={s.busy === "stop"} data-testid="panel-stop">
              Stop
            </Button>
          </span>
        </div>
      </div>

      {s.status === "paused" ? <Notice tone="caution" title="Paused">Nothing is listened to, read or answered until you resume.</Notice> : null}
      {s.status === "ended" ? <Notice title="This session has ended">Its questions and answers were not stored{d.history_enabled ? " outside the encrypted history you switched on" : ""}. Start a new session to continue.</Notice> : null}
      {s.problem ? (
        <Notice tone="alert" title={s.problem.title} action={<Button size="sm" variant="ghost" onClick={() => s.setProblem(null)}>Dismiss</Button>}>
          {s.problem.detail}
        </Notice>
      ) : null}

      {live ? <ListenControls s={s} /> : null}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
        className="flex flex-col gap-2"
      >
        <Field label="Question" hint="Type or paste what was asked. Ctrl + Enter answers it.">
          {(p) => (
            <Textarea
              {...p}
              ref={box}
              rows={compact ? 2 : 3}
              value={question}
              disabled={!active}
              onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                  e.preventDefault();
                  submit();
                }
              }}
              data-testid="panel-question"
            />
          )}
        </Field>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="submit" variant="primary" disabled={!active || !question.trim()} data-testid="panel-ask">
            Answer
          </Button>
          <Button onClick={() => redo("regenerate")} disabled={!active || !lastAsked} data-testid="panel-regenerate">
            Regenerate
          </Button>
          <Button onClick={() => redo("simplify")} disabled={!active || !lastAsked} data-testid="panel-simplify">
            Simplify
          </Button>
          <Button onClick={() => redo("expand")} disabled={!active || !lastAsked} data-testid="panel-expand">
            Expand
          </Button>
          <Button variant="ghost" onClick={() => void s.clear()} disabled={s.status === "ended"} busy={s.busy === "clear"} data-testid="panel-clear">
            Clear
          </Button>
        </div>
      </form>

      <div className={cn("grid gap-2", compact ? "grid-cols-2" : "sm:grid-cols-3")}>
        <Field label="Answer format">
          {(p) => (
            <Select {...p} value={s.settings.format} onChange={(e) => s.setSettings({ ...s.settings, format: e.target.value })} data-testid="panel-format">
              <option value="">Chosen for the question</option>
              {formats.map((f) => (
                <option key={f.key} value={f.key}>
                  {f.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Answer language">
          {(p) => (
            <Select {...p} value={s.settings.language} onChange={(e) => s.setSettings({ ...s.settings, language: e.target.value })} data-testid="panel-language">
              {languages.map((l) => (
                <option key={l.key} value={l.key}>
                  {l.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Answer as">
          {(p) => (
            <Select {...p} value={s.settings.persona} onChange={(e) => s.setSettings({ ...s.settings, persona: e.target.value })} data-testid="panel-persona">
              {personas.map((x) => (
                <option key={x.key} value={x.key}>
                  {humanize(x.key)}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>

      <section aria-label="Current question and answer" aria-live="polite" aria-busy={working} className="rounded-md border border-rule bg-surface p-3" data-testid="panel-current" data-state={current?.state ?? "idle"} data-generation={current?.generation ?? ""}>
        <h3 className="text-[0.875em] font-semibold text-ink-2">Current question</h3>
        {current ? (
          <>
            <p className="mb-2 text-[1.15em] font-semibold" data-testid="current-question">
              {current.asked}
            </p>
            {current.state === "waiting" ? <p className="text-ink-2">Finding the answer.</p> : null}
            {current.state === "cancelled" ? <p className="text-caution" data-testid="answer-cancelled">This answer was stopped{current.answers.length ? " before it finished" : ""}.</p> : null}
            {current.state === "failed" ? <p className="text-alert">The answer could not be produced: {current.error}</p> : null}
            <div className="flex flex-col gap-5">
              {current.answers.map((a) => (
                <Answer key={a.index} a={a} canAsk={active} onAsk={(q) => void s.ask(q)} />
              ))}
            </div>
            {first?.needsClarification ? <Notice tone="caution" className="mt-2" title="The question was not clear">Rephrase it, or add what it refers to.</Notice> : null}
          </>
        ) : (
          <p className="text-ink-2" data-testid="panel-empty">
            No question yet. {active ? "Type one above to get talking points first, then the short answer, then detail." : ""}
          </p>
        )}
      </section>

      <section aria-label="Previous turns">
        <h3 className="mb-1 text-[0.875em] font-semibold text-ink-2">Previous turns</h3>
        <Previous turns={s.previous} />
      </section>

      <footer className="flex flex-col gap-2 border-t border-rule pt-2 text-[0.8em]">
        <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[auto_1fr]">
          <dt className="text-ink-2">Connection</dt>
          <dd data-testid="panel-connectivity" className={cn(!s.conn.online || s.conn.reachable === false ? "font-semibold text-alert" : "")}>
            {connText}
          </dd>
          <dt className="text-ink-2">Provider</dt>
          <dd data-testid="panel-provider">{providerText(first?.model ?? null)}</dd>
          <dt className="text-ink-2">Latency</dt>
          <dd data-testid="panel-latency">
            {latency
              ? Object.entries(latency)
                  .map(([k, v]) => `${LATENCY_NAMES[k] ?? humanize(k)} ${fmtMs(v)}${current?.targets?.[k] ? ` (target ${fmtMs(current.targets[k])}${current.misses.includes(k) ? ", missed" : ""})` : ""}`)
                  .join(", ")
              : "Measured when an answer finishes"}
          </dd>
        </dl>
        <details>
          <summary className="cursor-pointer text-ink-2">Latency of this session against the targets</summary>
          <table className="mt-1 w-full text-left">
            <thead>
              <tr className="text-ink-2">
                <th className="font-semibold">Step</th>
                <th className="font-semibold">Samples</th>
                <th className="font-semibold">Median</th>
                <th className="font-semibold">95th percentile</th>
                <th className="font-semibold">Target</th>
                <th className="font-semibold">Misses</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(report)
                .filter(([, v]) => v && typeof v === "object" && "p50" in v)
                .map(([k, v]) => (
                  <tr key={k}>
                    <td>{LATENCY_NAMES[k] ?? humanize(k)}</td>
                    <td className="num">{v.n ?? 0}</td>
                    <td className="num">{fmtMs(v.p50)}</td>
                    <td className="num">{fmtMs(v.p95)}</td>
                    <td className="num">{v.target_ms ? fmtMs(v.target_ms) : "none"}</td>
                    <td className={cn("num", v.misses ? "font-semibold text-alert" : "")}>{v.misses ?? 0}</td>
                  </tr>
                ))}
            </tbody>
          </table>
          {report.measured_on ? <p className="mt-1 text-ink-2">Measured on: {Object.entries(report.measured_on).map(([k, v]) => `${humanize(k).toLowerCase()} ${String(v)}`).join(", ")}.</p> : null}
        </details>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-ink-2">Text size</span>
          <Button size="sm" onClick={() => changeFont(-1)} disabled={font === FONT_SIZES[0]} aria-label="Smaller text" data-testid="font-smaller">
            A-
          </Button>
          <span className="num" data-testid="font-size">
            {font} px
          </span>
          <Button size="sm" onClick={() => changeFont(1)} disabled={font === FONT_SIZES[FONT_SIZES.length - 1]} aria-label="Larger text" data-testid="font-larger">
            A+
          </Button>
          <Button size="sm" onClick={() => theme.setChoice(theme.resolved === "dark" ? "light" : "dark")} data-testid="panel-theme">
            {theme.resolved === "dark" ? "Light theme" : "Dark theme"}
          </Button>
          <Button size="sm" onClick={() => setHelp(true)} data-testid="panel-shortcuts">
            Shortcuts
          </Button>
          {s.dropped ? <span className="text-ink-2" data-testid="panel-dropped">{s.dropped} late update(s) from an earlier question were ignored.</span> : null}
        </div>
      </footer>

      <Dialog open={help} onOpenChange={setHelp} title="Keyboard shortcuts" description="Single keys work when the cursor is not in a text box.">
        <table className="w-full text-left text-sm" data-testid="shortcut-list">
          <tbody>
            {SHORTCUTS.map((k) => (
              <tr key={k.keys} className="border-b border-rule last:border-0">
                <th scope="row" className="py-1.5 pr-4 font-semibold whitespace-nowrap">
                  {k.keys}
                </th>
                <td className="py-1.5">{k.does}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <Checkbox
          className="mt-4"
          label="Single-key shortcuts are on"
          hint="Switch them off if you use speech input or a screen reader that sends single keys."
          checked={keysOn}
          onChange={(e) => {
            setKeysOn(e.target.checked);
            window.localStorage.setItem(SHORTCUTS_KEY, e.target.checked ? "on" : "off");
          }}
          data-testid="shortcuts-toggle"
        />
      </Dialog>
    </section>
  );
}
