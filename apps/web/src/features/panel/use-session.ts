"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type StreamEvent } from "@/lib/api/client";
import { describeError, keyFor } from "@/lib/api/hooks";
import type { Rec } from "@/lib/utils";
import { encodeWav, MAX_UTTERANCE_S, startCapture, type Capture, type CaptureSource } from "./capture";
import { admit, applyEvent, createGate, emptyTurn, type Gate, type Turn } from "./stream";

export type AskAction = "answer" | "regenerate" | "simplify" | "expand";
export type PanelSettings = { format: string; language: string; persona: string; autoAnswer: boolean };
export type Connectivity = { online: boolean; reachable: boolean | null; roundTripMs: number | null; checkedAt: number | null };
export type Listening = { on: boolean; source: CaptureSource | null; level: number; heard: string; engine: string | null; evidence: string | null; note: string | null };

const SESSION_PATH = "/interview/sessions/{session_id}" as const;

/**
 * Everything the interview panel does, for one session: asking, the guarded answer stream, pause, stop,
 * clear, pasted captions, consented audio capture, and the connection and latency readings.
 * Questions and answers live in this component's memory only. Leaving the page drops them.
 */
export function useInterviewSession(sessionId: string) {
  const qc = useQueryClient();
  const path = { path: { session_id: sessionId } };
  const [conn, setConn] = useState<Connectivity>({ online: typeof navigator === "undefined" ? true : navigator.onLine, reachable: null, roundTripMs: null, checkedAt: null });

  const session = useQuery<Rec, ApiError>({
    queryKey: keyFor(SESSION_PATH, path),
    queryFn: async ({ signal }) => {
      const t0 = performance.now();
      try {
        const data = await api.get<Rec>(SESSION_PATH, { ...path, signal });
        setConn((c) => ({ ...c, reachable: true, roundTripMs: Math.round(performance.now() - t0), checkedAt: Date.now() }));
        return data;
      } catch (e) {
        if (e instanceof ApiError && e.code === "network") setConn((c) => ({ ...c, reachable: false, roundTripMs: null, checkedAt: Date.now() }));
        throw e;
      }
    },
    refetchInterval: 20_000,
  });
  const meta = useQuery<Rec, ApiError>({ queryKey: keyFor("/interview/meta"), queryFn: ({ signal }) => api.get<Rec>("/interview/meta", { signal }), staleTime: 600_000 });

  const [turn, setTurn] = useState<Turn | null>(null);
  const [previous, setPrevious] = useState<Turn[]>([]);
  const [settings, setSettings] = useState<PanelSettings>({ format: "", language: "", persona: "", autoAnswer: true });
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<{ title: string; detail?: string } | null>(null);
  const [dropped, setDropped] = useState(0);
  const [detected, setDetected] = useState<Rec[]>([]);
  const [listening, setListening] = useState<Listening>({ on: false, source: null, level: 0, heard: "", engine: null, evidence: null, note: null });

  const gate = useRef<Gate | null>(null);
  const abort = useRef<AbortController | null>(null);
  const turnRef = useRef<Turn | null>(null);
  const capture = useRef<Capture | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  const sending = useRef(false);
  const settingsRef = useRef(settings);
  turnRef.current = turn;
  settingsRef.current = settings;

  const data = session.data;
  const status = (data?.status ?? "unknown") as string;
  const applicationId = (data?.application_id ?? "") as string;

  // the session's own configuration is the starting point for the selectors
  useEffect(() => {
    if (!data) return;
    setSettings((s) => ({ ...s, format: s.format || (data.config?.answer_format ?? ""), language: s.language || (data.config?.language ?? "en"), persona: s.persona || (data.config?.persona ?? "") }));
  }, [data]);

  useEffect(() => {
    const on = () => setConn((c) => ({ ...c, online: true }));
    const off = () => setConn((c) => ({ ...c, online: false }));
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => {
      window.removeEventListener("online", on);
      window.removeEventListener("offline", off);
    };
  }, []);

  const refresh = useCallback(() => qc.invalidateQueries({ queryKey: keyFor(SESSION_PATH, { path: { session_id: sessionId } }) }), [qc, sessionId]);

  const closeStream = useCallback(() => {
    if (gate.current) gate.current.closed = true;
    abort.current?.abort();
    abort.current = null;
  }, []);

  const stopListening = useCallback((note: string | null = null) => {
    if (timer.current) clearInterval(timer.current);
    timer.current = null;
    capture.current?.stop();
    capture.current = null;
    setListening((l) => ({ ...l, on: false, level: 0, heard: "", note }));
  }, []);

  const ask = useCallback(
    async (text: string, action: AskAction = "answer") => {
      const asked = text.trim();
      if (!asked || !applicationId) return;
      closeStream();
      const prior = turnRef.current;
      if (prior && prior.answers.length > 0 && action === "answer") setPrevious((p) => [prior, ...p].slice(0, 30));
      const g = createGate(sessionId, applicationId);
      const controller = new AbortController();
      gate.current = g;
      abort.current = controller;
      setProblem(null);
      setDetected([]);
      setTurn(emptyTurn(asked));
      const s = settingsRef.current;
      const currentFormat = prior?.answers[0]?.format ?? null;
      const body = { text: asked, action, format: (action === "simplify" || action === "expand" ? currentFormat : null) ?? (s.format || null), language: s.language || null, persona: s.persona || null };
      try {
        await api.stream(
          "/interview/sessions/{session_id}/answer/stream",
          body,
          (ev: StreamEvent) => {
            if (!admit(g, ev)) {
              setDropped((n) => n + 1);
              return;
            }
            setTurn((t) => (t && gate.current === g ? applyEvent(t, ev) : t));
          },
          { path: { session_id: sessionId }, signal: controller.signal },
        );
        if (gate.current === g) setTurn((t) => (t && t.state !== "complete" && t.state !== "cancelled" ? { ...t, state: t.answers.length ? "complete" : "cancelled" } : t));
      } catch (e) {
        if ((e as Error)?.name === "AbortError") return;
        if (gate.current !== g) return;
        const d = describeError(e);
        setTurn((t) => (t ? { ...t, state: "failed", error: d.title } : t));
        setProblem(d);
      } finally {
        if (gate.current === g) void refresh();
      }
    },
    [applicationId, closeStream, refresh, sessionId],
  );

  const setState = useCallback(
    async (action: "pause" | "resume" | "stop" | "clear") => {
      // act locally first: pause and stop take effect at once, whatever the network does
      if (action !== "resume") closeStream();
      if (action === "pause" || action === "stop") stopListening(action === "pause" ? "Capture stopped because the session was paused." : null);
      if (action === "pause" || action === "stop") setTurn((t) => (t && (t.state === "waiting" || t.state === "streaming") ? { ...t, state: "cancelled" } : t));
      if (action === "clear") {
        setTurn(null);
        setPrevious([]);
        setDetected([]);
        setListening((l) => ({ ...l, heard: "" }));
      }
      setBusy(action);
      setProblem(null);
      try {
        const next = await api.post<Rec>("/interview/sessions/{session_id}/state", { action }, { path: { session_id: sessionId } });
        qc.setQueryData(keyFor(SESSION_PATH, { path: { session_id: sessionId } }), (old: Rec | undefined) => ({ ...(old ?? {}), ...next }));
        return next;
      } catch (e) {
        setProblem(describeError(e));
        return null;
      } finally {
        setBusy(null);
        void refresh();
      }
    },
    [closeStream, qc, refresh, sessionId, stopListening],
  );

  /** Pasted captions or typed speech: the server looks for questions in it and stores nothing. */
  const ingest = useCallback(
    async (text: string, source: "manual" | "pasted_captions" = "pasted_captions") => {
      const body = text.trim();
      if (!body) return;
      setBusy("ingest");
      setProblem(null);
      try {
        const out = await api.post<Rec>("/interview/sessions/{session_id}/ingest", { text: body.slice(0, 4000), final: true, source }, { path: { session_id: sessionId } });
        if (out.accepted === false) {
          setProblem({ title: `The session is ${out.reason}. Resume it to continue.` });
          return;
        }
        const found = (out.questions ?? []) as Rec[];
        setDetected(found);
        if (found.length === 0) setProblem({ title: "No question was found in that text.", detail: "Type the question itself in the box above to get an answer." });
        else if (settingsRef.current.autoAnswer) void ask(found.map((q) => q.text as string).join(" "));
      } catch (e) {
        setProblem(describeError(e));
      } finally {
        setBusy(null);
      }
    },
    [ask, sessionId],
  );

  const sendUtterance = useCallback(async () => {
    const cap = capture.current;
    if (!cap || sending.current || cap.seconds() < 0.6) return;
    sending.current = true;
    const forceFinal = cap.seconds() >= MAX_UTTERANCE_S - 5;
    try {
      const wav = encodeWav(cap.take());
      const out = await api.sendBytes<Rec>("/interview/sessions/{session_id}/audio", wav, "audio/wav", {
        path: { session_id: sessionId },
        query: { source: cap.source, final: forceFinal ? true : undefined, client_sent_ms: Math.round(performance.now()), speech_started_ms: Math.round(cap.startedAt) },
      });
      if (capture.current !== cap) return; // paused or stopped while the request was in flight: ignore the result
      if (out.accepted === false) {
        stopListening(`Capture stopped: the session is ${out.reason}.`);
        return;
      }
      if (out.transcribed === false) {
        if (out.reason === "no_speech") {
          cap.reset();
          setListening((l) => ({ ...l, heard: "" }));
          return;
        }
        stopListening(`No permitted speech engine could recognise the audio (${String(out.reason ?? "unavailable").replace(/_/g, " ")}). ${out.fallback ?? "Type or paste the question instead."}`);
        return;
      }
      setListening((l) => ({ ...l, heard: String(out.text ?? ""), engine: (out.engine as string) ?? l.engine, evidence: (out.evidence as string) ?? l.evidence }));
      const final = out.boundary?.final === true;
      if (final) {
        cap.reset();
        const found = (out.questions ?? []) as Rec[];
        if (found.length) {
          setDetected(found);
          if (settingsRef.current.autoAnswer) void ask(found.map((q) => q.text as string).join(" "));
        }
        setListening((l) => ({ ...l, heard: "" }));
      }
    } catch (e) {
      if (capture.current === cap) stopListening(describeError(e).title);
    } finally {
      sending.current = false;
    }
  }, [ask, sessionId, stopListening]);

  const startListening = useCallback(
    async (source: CaptureSource, deviceId: string | null) => {
      if (capture.current) return;
      setProblem(null);
      try {
        const cap = await startCapture(
          source,
          deviceId,
          (rms) => setListening((l) => (Math.abs(l.level - rms) > 0.01 ? { ...l, level: rms } : l)),
          () => stopListening("Capture ended because the audio source was closed."),
        );
        capture.current = cap;
        setListening({ on: true, source, level: 0, heard: "", engine: null, evidence: null, note: null });
        timer.current = setInterval(() => void sendUtterance(), 2000);
      } catch (e) {
        const name = (e as Error)?.name;
        setProblem({
          title: name === "NotAllowedError" ? "The browser did not allow audio capture." : name === "NotFoundError" ? "No audio input was found." : ((e as Error)?.message ?? "Audio capture could not start."),
          detail: name === "NotAllowedError" ? "Allow the microphone for this site in the browser's address bar, or type the question instead." : undefined,
        });
      }
    },
    [sendUtterance, stopListening],
  );

  // leaving the panel ends any stream and any capture
  useEffect(
    () => () => {
      closeStream();
      if (timer.current) clearInterval(timer.current);
      capture.current?.stop();
      capture.current = null;
    },
    [closeStream],
  );

  // a session that is no longer active cannot be listened to
  useEffect(() => {
    if (status !== "active" && status !== "unknown" && capture.current) stopListening(`Capture stopped: the session is ${status}.`);
  }, [status, stopListening]);

  return {
    session, meta, data, status, applicationId, turn, previous, settings, setSettings, busy, problem, setProblem, dropped, detected, listening, conn,
    ask, ingest, startListening, stopListening,
    pause: () => setState("pause"),
    resume: () => setState("resume"),
    stop: () => setState("stop"),
    clear: () => setState("clear"),
  };
}

export type InterviewSession = ReturnType<typeof useInterviewSession>;
