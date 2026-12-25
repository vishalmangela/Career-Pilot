import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/** Loose record for API payloads the OpenAPI document describes only as an object. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Rec = Record<string, any>;

const dateFmt = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
const dateTimeFmt = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });

function parse(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === "") return null;
  const d = value instanceof Date ? value : new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function fmtDate(value: string | number | Date | null | undefined, empty = "not set"): string {
  const d = parse(value);
  return d ? dateFmt.format(d) : empty;
}

export function fmtDateTime(value: string | number | Date | null | undefined, empty = "not set"): string {
  const d = parse(value);
  return d ? dateTimeFmt.format(d) : empty;
}

export function fmtTime(value: string | number | Date | null | undefined, empty = ""): string {
  const d = parse(value);
  return d ? timeFmt.format(d) : empty;
}

/** "3 days ago", "in 2 hours". Falls back to the date when further than 30 days away. */
export function relTime(value: string | number | Date | null | undefined, now: Date = new Date(), empty = "never"): string {
  const d = parse(value);
  if (!d) return empty;
  const diff = d.getTime() - now.getTime();
  const abs = Math.abs(diff);
  const units: Array<[number, string]> = [
    [60_000, "minute"],
    [3_600_000, "hour"],
    [86_400_000, "day"],
  ];
  if (abs < 45_000) return "just now";
  if (abs > 30 * 86_400_000) return fmtDate(d);
  let label = "";
  for (let i = units.length - 1; i >= 0; i--) {
    const [ms, name] = units[i];
    if (abs >= ms || i === 0) {
      const n = Math.max(1, Math.round(abs / ms));
      label = `${n} ${name}${n === 1 ? "" : "s"}`;
      break;
    }
  }
  return diff < 0 ? `${label} ago` : `in ${label}`;
}

export function fmtNumber(value: number | null | undefined, digits = 0, empty = "n/a"): string {
  if (value === null || value === undefined || Number.isNaN(value)) return empty;
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: digits, minimumFractionDigits: 0 }).format(value);
}

/** Money without inventing precision: whole units, the ISO code spelled out. */
export function fmtMoney(value: number | null | undefined, currency: string | null | undefined, empty = "not stated"): string {
  if (value === null || value === undefined || Number.isNaN(value)) return empty;
  const n = new Intl.NumberFormat(undefined, { maximumFractionDigits: value < 100 ? 2 : 0 }).format(value);
  return currency ? `${currency} ${n}` : n;
}

export function fmtRange(low: number | null | undefined, high: number | null | undefined, currency?: string | null, period?: string | null): string {
  if ((low === null || low === undefined) && (high === null || high === undefined)) return "not stated";
  const per = period ? ` per ${period}` : "";
  if (low !== null && low !== undefined && high !== null && high !== undefined && low !== high) {
    return `${fmtMoney(low, currency)} to ${fmtNumber(high)}${per}`;
  }
  return `${fmtMoney(low ?? high, currency)}${per}`;
}

/** A share between 0 and 1 as a percentage. `null` means the denominator was empty. */
export function fmtPct(value: number | null | undefined, digits = 0, empty = "no data"): string {
  if (value === null || value === undefined || Number.isNaN(value)) return empty;
  return `${fmtNumber(value * 100, digits)}%`;
}

export function fmtBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "n/a";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${fmtNumber(bytes / 1024, 0)} KB`;
  return `${fmtNumber(bytes / 1024 / 1024, 1)} MB`;
}

export function fmtMs(ms: number | null | undefined, empty = "not measured"): string {
  if (ms === null || ms === undefined) return empty;
  return ms >= 1000 ? `${fmtNumber(ms / 1000, 1)} s` : `${Math.round(ms)} ms`;
}

const WORDS: Record<string, string> = {
  ats: "ATS", jd: "JD", hr: "HR", sso: "SSO", mfa: "MFA", api: "API", csv: "CSV", pdf: "PDF", xlsx: "Excel", docx: "Word",
  smtp: "SMTP", imap: "IMAP", sla: "SLA", ctc: "CTC", id: "ID", ai: "AI", url: "URL", ics: "ICS", stt: "speech-to-text",
};

/** `resume_generated` -> "Resume generated". For keys the API returns without a label. */
export function humanize(key: string | null | undefined): string {
  if (!key) return "";
  const parts = String(key).replace(/[_\-.]+/g, " ").trim().split(/\s+/);
  const out = parts.map((p) => WORDS[p.toLowerCase()] ?? p.toLowerCase()).join(" ");
  return out.charAt(0).toUpperCase() + out.slice(1);
}

export function shortHash(hash: string | null | undefined, n = 12): string {
  if (!hash) return "none";
  return hash.length > n ? `${hash.slice(0, n)}…` : hash;
}

export function plural(n: number, one: string, many?: string): string {
  return `${fmtNumber(n)} ${n === 1 ? one : (many ?? `${one}s`)}`;
}

/** Splits a comma or newline separated field into trimmed values. */
export function splitList(text: string): string[] {
  return text.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
}

export type Tone = "neutral" | "airway" | "clearance" | "terrain" | "caution" | "alert";

const STATUS_TONE: Record<string, Tone> = {
  // facts, documents, cases
  verified: "terrain", needs_verification: "caution", extracted: "caution", draft: "caution", rejected: "alert", conflict: "alert",
  clean: "terrain", quarantined: "alert", pending_scan: "caution", ok: "terrain",
  // approvals
  pending: "clearance", approved: "terrain", expired: "neutral", invalidated: "neutral", consumed: "neutral", used: "neutral",
  // applications
  discovered: "neutral", analyzed: "neutral", shortlisted: "airway", resume_generated: "airway", review: "clearance",
  submitting: "caution", uncertain: "caution", submitted: "terrain", responded: "terrain", screening: "terrain",
  scheduled: "terrain", interviewed: "terrain", offer: "terrain", withdrawn: "neutral", closed: "neutral",
  // integrations and runs
  connected: "terrain", ready: "terrain", confirmed: "terrain", active: "terrain", enabled: "terrain", sent: "terrain",
  failed: "alert", error: "alert", blocked: "alert", disabled: "neutral", untested: "neutral", mock: "caution",
  sandbox: "caution", local: "caution", live: "terrain", ended: "neutral", paused: "caution", due: "caution",
  eligible: "terrain", ineligible: "alert", unknown: "caution", pass: "terrain", fail: "alert", scored: "terrain",
  open: "caution", resolved: "terrain", dismissed: "neutral", cancelled: "neutral", completed: "terrain", running: "airway",
  highest: "terrain", high: "terrain", medium: "caution", low: "neutral", critical: "alert", warning: "caution", info: "airway",
  needs_work: "caution", practised: "terrain", new: "neutral", confident: "terrain",
};

export function toneFor(status: string | null | undefined): Tone {
  if (!status) return "neutral";
  return STATUS_TONE[String(status).toLowerCase()] ?? "neutral";
}

export const TONE_VAR: Record<Tone, string> = {
  neutral: "var(--rule)",
  airway: "var(--airway)",
  clearance: "var(--clearance)",
  terrain: "var(--terrain)",
  caution: "var(--caution)",
  alert: "var(--alert)",
};

/** Only same-origin paths are accepted as a return address after signing in. */
export function safeNext(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\")) return "/";
  return next;
}
