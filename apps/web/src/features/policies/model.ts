/**
 * The typed policy definition is the source of truth. The visual editor draws it as a graph and edits it
 * through forms; the server validates, normalises and simulates every change before anything is saved.
 */

export type Condition = { field: string; op: string; value: unknown };
export type Action = { type: string; params: Record<string, unknown> };
export type Branch = { name: string; when: Condition[]; actions: Action[]; stop: boolean };
export type Schedule = { kind: "interval" | "daily"; every_hours: number | null; at: string | null; days: string[]; timezone: string };
export type Definition = {
  schema_version: number;
  name: string;
  description: string;
  trigger: { type: string; schedule: Schedule | null };
  search: {
    roles: string[]; locations: string[]; remote_countries: string[]; max_posting_age_days: number | null; sources: string[];
    exclude_employers: string[]; exclude_prior_applications: boolean;
  };
  branches: Branch[];
  limits: {
    max_applications_per_day: number; max_emails_per_day: number; max_followups: number; followup_business_days: number[];
    max_retries: number; max_jobs_per_run: number; budget_per_run: number | null;
  };
  approvals: { email: "always" | "policy"; submission: "always" | "policy" };
  thresholds: Record<string, number>;
};

export type FlowNode = { id: string; kind: "trigger" | "search" | "branch" | "action" | "approval" | "external"; title: string; lines: string[]; x: number; y: number; branch?: number; action?: number };
export type FlowEdge = { id: string; source: string; target: string; label?: string };

/** Actions that reach outside the product. Shown in the clearance colour everywhere. */
export const EXTERNAL_ACTIONS = ["send_email", "submit_application"] as const;
export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export const OPS = [">=", ">", "<=", "<", "==", "!=", "in", "not_in", "contains"] as const;

const ACTION_TEXT: Record<string, string> = {
  shortlist: "Shortlist the posting",
  prioritize: "Mark it as a priority",
  prepare_resume: "Prepare a tailored resume",
  prepare_cover_letter: "Prepare a cover letter",
  prepare_email: "Prepare an e-mail draft",
  request_approval: "Ask for your approval",
  send_email: "Send the e-mail",
  submit_application: "Submit the application",
  schedule_followups: "Schedule follow-ups",
  archive: "Archive the posting",
  notify: "Notify you",
};
const OP_TEXT: Record<string, string> = { ">=": "is at least", ">": "is more than", "<=": "is at most", "<": "is less than", "==": "is", "!=": "is not", in: "is one of", not_in: "is none of", contains: "contains" };

export function actionText(type: string): string {
  return ACTION_TEXT[type] ?? type.replaceAll("_", " ");
}

export function isExternal(type: string): boolean {
  return (EXTERNAL_ACTIONS as readonly string[]).includes(type);
}

export function conditionText(c: Condition): string {
  const value = Array.isArray(c.value) ? c.value.join(", ") : String(c.value);
  return `${c.field.replaceAll("_", " ")} ${OP_TEXT[c.op] ?? c.op} ${value}`;
}

export function scheduleText(s: Schedule | null | undefined): string {
  if (!s) return "Only when you run it";
  const days = s.days.length === 7 || s.days.length === 0 ? "every day" : `on ${s.days.join(", ")}`;
  return s.kind === "daily" ? `At ${s.at ?? "a time not set"} ${days} (${s.timezone})` : `Every ${s.every_hours ?? "?"} hours, ${days} (${s.timezone})`;
}

/**
 * External actions this definition would take without asking for each item. Only a preview for the editor:
 * the server computes the authoritative list and refuses to enable such a revision without an acknowledgement.
 */
export function automaticExternal(d: Definition): string[] {
  const out = new Set<string>();
  for (const b of d.branches)
    for (const a of b.actions) {
      if (a.type === "send_email" && d.approvals.email === "policy") out.add(a.type);
      if (a.type === "submit_application" && d.approvals.submission === "policy") out.add(a.type);
    }
  return [...out].sort();
}

const COL = 290;
const ROW = 104;

/** Lays the definition out as trigger, search, then one column per branch with its actions underneath. */
export function toFlow(d: Definition): { nodes: FlowNode[]; edges: FlowEdge[] } {
  const nodes: FlowNode[] = [];
  const edges: FlowEdge[] = [];
  const width = Math.max(1, d.branches.length);
  const centre = ((width - 1) * COL) / 2;
  nodes.push({ id: "trigger", kind: "trigger", title: "When", lines: [scheduleText(d.trigger.schedule)], x: centre, y: 0 });
  const s = d.search;
  nodes.push({
    id: "search", kind: "search", title: "Look at postings", x: centre, y: ROW,
    lines: [
      s.roles.length ? s.roles.join(", ") : "Any role",
      [...s.locations, ...s.remote_countries.map((c) => `remote ${c}`)].join(", ") || "Any location",
      s.max_posting_age_days ? `Posted in the last ${s.max_posting_age_days} days` : "Any posting age",
    ],
  });
  edges.push({ id: "e-trigger-search", source: "trigger", target: "search" });
  d.branches.forEach((b, i) => {
    const id = `branch-${i}`;
    nodes.push({ id, kind: "branch", title: b.name || `Branch ${i + 1}`, lines: b.when.length ? b.when.map(conditionText) : ["Every posting"], x: i * COL, y: ROW * 2 + 16, branch: i });
    edges.push({ id: `e-search-${id}`, source: "search", target: id, label: i === 0 ? "first" : b.stop ? "otherwise" : "also" });
    let prev = id;
    b.actions.forEach((a, j) => {
      const aid = `${id}-action-${j}`;
      const external = isExternal(a.type);
      const asks = (a.type === "send_email" && d.approvals.email === "always") || (a.type === "submit_application" && d.approvals.submission === "always");
      nodes.push({
        id: aid, kind: a.type === "request_approval" ? "approval" : external ? "external" : "action", title: actionText(a.type), x: i * COL, y: ROW * (3 + j) + 32, branch: i, action: j,
        lines: external ? [asks ? "Waits for your approval of each one" : "Without asking each time"] : [],
      });
      edges.push({ id: `e-${prev}-${aid}`, source: prev, target: aid });
      prev = aid;
    });
  });
  return { nodes, edges };
}

export function blankBranch(n: number): Branch {
  return { name: `Branch ${n}`, when: [{ field: "score", op: ">=", value: 85 }, { field: "eligibility", op: "!=", value: "ineligible" }], actions: [{ type: "shortlist", params: {} }], stop: true };
}

/** A value typed into a condition: numbers stay numbers, lists split on commas for the list operators. */
export function parseValue(op: string, text: string): unknown {
  if (op === "in" || op === "not_in") return text.split(",").map((x) => x.trim()).filter(Boolean);
  const n = Number(text);
  return text.trim() !== "" && Number.isFinite(n) ? n : text;
}

export function valueText(value: unknown): string {
  return Array.isArray(value) ? value.join(", ") : String(value ?? "");
}
