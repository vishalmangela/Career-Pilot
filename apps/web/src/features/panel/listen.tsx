"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Evidence } from "@/components/ui/feedback";
import { Field, Select, Textarea } from "@/components/ui/form";
import { humanize } from "@/lib/utils";
import { listMicrophones, type Microphone } from "./capture";
import type { InterviewSession } from "./use-session";

const SOURCE_TEXT: Record<string, string> = {
  manual: "Typed input only. No audio is captured in this session.",
  pasted_captions: "Captions you paste. No audio is captured in this session.",
  microphone: "Your microphone, when you switch it on below.",
  meeting_audio: "Audio of a tab or screen you choose in the browser's sharing prompt, when you switch it on below.",
};

/** What the session may listen to, and the controls for it. Shown for live sessions only. */
export function ListenControls({ s }: { s: InterviewSession }) {
  const source = (s.data?.config?.capture_source ?? "manual") as string;
  const audio = source === "microphone" || source === "meeting_audio";
  const active = s.status === "active";
  const [mics, setMics] = useState<Microphone[]>([]);
  const [deviceId, setDeviceId] = useState("");
  const [captions, setCaptions] = useState("");

  useEffect(() => {
    if (source !== "microphone") return;
    let alive = true;
    const load = () => void listMicrophones().then((m) => alive && setMics(m)).catch(() => undefined);
    load();
    navigator.mediaDevices?.addEventListener?.("devicechange", load);
    return () => {
      alive = false;
      navigator.mediaDevices?.removeEventListener?.("devicechange", load);
    };
  }, [source, s.listening.on]);

  return (
    <section aria-label="Listening" className="rounded-md border border-rule bg-surface p-3" data-testid="listen-controls">
      <h3 className="text-[1em] font-semibold">Listening</h3>
      <p className="text-[0.875em] text-ink-2">
        This session may use: {SOURCE_TEXT[source] ?? humanize(source)} Consent was recorded when the session started
        {s.data?.consent?.other_participants_audio ? ", including for other participants' audio" : ""}. Nothing heard is stored
        {s.data?.history_enabled ? " except the encrypted history you switched on" : ""}.
      </p>
      {audio ? (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          {source === "microphone" ? (
            <Field label="Microphone" className="min-w-48 flex-1">
              {(p) => (
                <Select {...p} value={deviceId} onChange={(e) => setDeviceId(e.target.value)} disabled={s.listening.on} data-testid="mic-select">
                  <option value="">System default</option>
                  {mics.map((m) => (
                    <option key={m.deviceId} value={m.deviceId}>
                      {m.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          ) : null}
          {s.listening.on ? (
            <Button variant="stop" onClick={() => s.stopListening("You stopped the capture.")} data-testid="capture-stop">
              Stop capturing audio
            </Button>
          ) : (
            <Button variant="primary" disabled={!active} onClick={() => void s.startListening(source as "microphone" | "meeting_audio", deviceId || null)} data-testid="capture-start">
              {source === "microphone" ? "Start capturing the microphone" : "Choose the tab or screen to listen to"}
            </Button>
          )}
        </div>
      ) : null}
      {s.listening.on ? (
        <div className="mt-2">
          <div className="h-2 w-full overflow-hidden rounded-full bg-sunken" role="meter" aria-label="Input level" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(Math.min(1, s.listening.level * 6) * 100)}>
            <div className="h-full bg-alert" style={{ width: `${Math.round(Math.min(1, s.listening.level * 6) * 100)}%` }} />
          </div>
          <p className="mt-1 text-[0.875em] text-ink-2" aria-live="polite" data-testid="heard-text">
            {s.listening.heard ? `Heard so far: ${s.listening.heard}` : "Listening for speech."}
          </p>
        </div>
      ) : null}
      {s.listening.engine ? (
        <p className="mt-1 flex flex-wrap items-center gap-2 text-[0.875em] text-ink-2">
          Speech engine: {s.listening.engine} <Evidence label={s.listening.evidence} />
        </p>
      ) : null}
      {s.listening.note ? (
        <p className="mt-1 text-[0.875em] text-caution" role="status" data-testid="capture-note">
          {s.listening.note}
        </p>
      ) : null}
      <form
        className="mt-3 flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void s.ingest(captions, source === "pasted_captions" ? "pasted_captions" : "manual").then(() => setCaptions(""));
        }}
      >
        <Field label="Paste captions or what was said" hint="Questions are picked out of the text. The text itself is not stored.">
          {(p) => <Textarea {...p} rows={3} value={captions} onChange={(e) => setCaptions(e.target.value)} disabled={!active} data-testid="captions-input" />}
        </Field>
        <div className="flex justify-end">
          <Button type="submit" size="sm" disabled={!active || !captions.trim()} busy={s.busy === "ingest"} data-testid="captions-submit">
            Find the questions
          </Button>
        </div>
      </form>
      {s.detected.length ? (
        <ul className="mt-2 flex flex-col gap-1" data-testid="detected-questions">
          {s.detected.map((q, i) => (
            <li key={i} className="flex flex-wrap items-center justify-between gap-2 rounded-sm bg-sunken/60 px-2 py-1 text-[0.875em]">
              <span>
                {q.text} <span className="text-ink-2">({humanize(q.kind)} question, {humanize(q.category).toLowerCase()})</span>
              </span>
              <Button size="sm" onClick={() => void s.ask(q.resolved_text ?? q.text)} disabled={!active}>
                Answer this
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
