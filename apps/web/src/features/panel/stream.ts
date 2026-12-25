/**
 * Answer-stream bookkeeping for the interview panel. Pure functions: no network, no React.
 *
 * The server tags every event with the session, the application, the turn number and a stream
 * generation. A newer question, a pause, a stop or a switch to another application supersedes a stream.
 * The gate below admits an event only when it belongs to the question now on screen, so a late event
 * from an older stream can never be shown as the current answer.
 */
import type { StreamEvent } from "@/lib/api/client";

export type AnswerView = {
  index: number;
  question: string;
  points: string[];
  summary: string;
  format: string | null;
  labels: string[];
  wordCount: number | null;
  expanded: string[];
  diagram: string;
  caseInfo: Record<string, unknown> | null;
  followUps: string[];
  keywords: string[];
  references: Array<Record<string, string>>;
  evidence: Array<Record<string, unknown>>;
  source: string | null;
  uncertainty: string;
  needsClarification: boolean;
  withinLimits: boolean | null;
  removedClaims: number;
  contradictions: Array<Record<string, string>>;
  languageSupport: string | null;
  model: Record<string, unknown> | null;
  done: boolean;
};

export type Turn = {
  /** what the user asked for, as typed or heard */
  asked: string;
  generation: number | null;
  turnNo: number | null;
  answers: AnswerView[];
  state: "waiting" | "streaming" | "complete" | "cancelled" | "failed";
  latency: Record<string, number> | null;
  targets: Record<string, number> | null;
  misses: string[];
  error: string | null;
};

export type Gate = {
  sessionId: string;
  applicationId: string;
  /** set by the first admitted event; later events must carry the same values */
  generation: number | null;
  turnNo: number | null;
  closed: boolean;
  dropped: number;
};

export function createGate(sessionId: string, applicationId: string): Gate {
  return { sessionId, applicationId, generation: null, turnNo: null, closed: false, dropped: 0 };
}

/** True when the event belongs to the stream this gate was opened for. Mutates the gate (locks on, counts drops). */
export function admit(gate: Gate, ev: StreamEvent): boolean {
  const ok = (() => {
    if (gate.closed) return false;
    if (ev.session_id !== gate.sessionId || ev.application_id !== gate.applicationId) return false;
    if (typeof ev.generation !== "number" || typeof ev.turn_no !== "number") return false;
    if (gate.generation === null) {
      gate.generation = ev.generation;
      gate.turnNo = ev.turn_no;
      return true;
    }
    return ev.generation === gate.generation && ev.turn_no === gate.turnNo;
  })();
  if (!ok) gate.dropped += 1;
  return ok;
}

export function emptyAnswer(index: number): AnswerView {
  return {
    index, question: "", points: [], summary: "", format: null, labels: [], wordCount: null, expanded: [], diagram: "", caseInfo: null, followUps: [], keywords: [],
    references: [], evidence: [], source: null, uncertainty: "", needsClarification: false, withinLimits: null, removedClaims: 0, contradictions: [],
    languageSupport: null, model: null, done: false,
  };
}

export function emptyTurn(asked: string): Turn {
  return { asked, generation: null, turnNo: null, answers: [], state: "waiting", latency: null, targets: null, misses: [], error: null };
}

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

/** Fold one admitted event into the turn. Returns a new object; the input is not changed. */
export function applyEvent(turn: Turn, ev: StreamEvent): Turn {
  const next: Turn = { ...turn, answers: turn.answers.map((a) => ({ ...a })) };
  if (typeof ev.generation === "number") next.generation = ev.generation;
  if (typeof ev.turn_no === "number") next.turnNo = ev.turn_no;
  if (ev.type === "cancelled") {
    next.state = "cancelled";
    return next;
  }
  if (ev.type === "end") {
    next.state = "complete";
    next.latency = (ev.latency_ms as Record<string, number>) ?? null;
    next.targets = (ev.targets_ms as Record<string, number>) ?? null;
    next.misses = strings(ev.misses);
    return next;
  }
  const i = typeof ev.answer_index === "number" ? ev.answer_index : 0;
  while (next.answers.length <= i) next.answers.push(emptyAnswer(next.answers.length));
  const a = next.answers[i];
  next.state = "streaming";
  if (typeof ev.question === "string" && ev.question) a.question = ev.question;
  switch (ev.type) {
    case "talking_point":
      if (typeof ev.text === "string") a.points = [...a.points, ev.text];
      break;
    case "summary":
      a.summary = typeof ev.text === "string" ? ev.text : "";
      a.format = typeof ev.format === "string" ? ev.format : null;
      a.labels = strings(ev.labels);
      a.wordCount = typeof ev.word_count === "number" ? ev.word_count : null;
      break;
    case "expanded":
      if (typeof ev.text === "string") a.expanded = [...a.expanded, ev.text];
      break;
    case "diagram":
      a.diagram = typeof ev.text === "string" ? ev.text : "";
      break;
    case "case":
      a.caseInfo = (ev.case as Record<string, unknown>) ?? null;
      break;
    case "follow_ups":
      a.followUps = strings(ev.items);
      break;
    case "done":
      a.done = true;
      a.source = typeof ev.source === "string" ? ev.source : null;
      a.uncertainty = typeof ev.uncertainty === "string" ? ev.uncertainty : "";
      a.keywords = strings(ev.keywords);
      a.references = Array.isArray(ev.references) ? (ev.references as Array<Record<string, string>>) : [];
      a.evidence = Array.isArray(ev.evidence) ? (ev.evidence as Array<Record<string, unknown>>) : [];
      a.withinLimits = typeof ev.within_limits === "boolean" ? ev.within_limits : null;
      a.removedClaims = typeof ev.removed_claims === "number" ? ev.removed_claims : 0;
      a.needsClarification = ev.needs_clarification === true;
      a.contradictions = Array.isArray(ev.contradictions) ? (ev.contradictions as Array<Record<string, string>>) : [];
      a.languageSupport = typeof ev.language_support === "string" ? ev.language_support : null;
      a.model = (ev.model as Record<string, unknown>) ?? null;
      break;
    default:
      break;
  }
  return next;
}

export const SOURCE_TEXT: Record<string, string> = {
  verified_case: "From one of your verified cases",
  facts: "From your verified facts",
  general_knowledge: "General knowledge, not your own experience",
  hypothetical: "Hypothetical approach, not something you have done",
  none: "No supporting material found",
};

/** Plain words for who produced the answer text. */
export function providerText(model: Record<string, unknown> | null): string {
  if (!model) return "Not answered yet";
  if (model.used === true) return `Re-worded by ${typeof model.provider === "string" ? model.provider : "a model"}`;
  const reason = typeof model.reason === "string" ? model.reason : "";
  if (reason === "model_not_enabled_for_capability") return "Composed on the server from your material. No model call.";
  if (reason.includes("deadline") || reason.includes("timeout")) return "Composed on the server. The model was too slow and was skipped.";
  return `Composed on the server from your material${reason ? ` (${reason.replace(/_/g, " ")})` : ""}`;
}
