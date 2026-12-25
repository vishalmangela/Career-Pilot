import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { AUTH_FILE, HERE, ROOT } from "../tools/session.mjs";
import { evidence, note, seed, settle } from "./support";

// AT-29 (frontend part): the built browser bundle holds no secret. Values are compared, never printed:
// a finding names the kind of secret and the file, not the value.

const STATIC = path.join(ROOT, "apps", "web", ".next", "static");

/** Settings that hold secrets on the server. Neither the name nor the value belongs in browser code. */
const SECRET_SETTINGS = [
  "CP_MASTER_KEY", "CP_BOOTSTRAP_TOKEN", "CP_POSTGRES_PASSWORD", "CP_REDIS_PASSWORD", "CP_TEMPORAL_DB_PASSWORD", "CP_GRAFANA_ADMIN_PASSWORD",
  "CP_DATABASE_URL", "CP_REDIS_URL", "CP_SSO_MICROSOFT_CLIENT_SECRET", "CP_SSO_GOOGLE_CLIENT_SECRET",
  "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "AWS_SECRET_ACCESS_KEY", "DEEPGRAM_API_KEY", "AZURE_SPEECH_KEY",
];

/** Shapes of real credentials, whoever they belong to. */
const KEY_SHAPES: Array<[string, RegExp]> = [
  ["Anthropic API key", /sk-ant-[A-Za-z0-9_-]{20,}/],
  ["OpenAI-style API key", /\bsk-(?:proj-)?[A-Za-z0-9]{32,}/],
  ["AWS access key id", /\bAKIA[0-9A-Z]{16}\b/],
  ["Google API key", /\bAIza[0-9A-Za-z_-]{35}\b/],
  ["GitHub token", /\bgh[pousr]_[A-Za-z0-9]{36,}\b/],
  ["Slack token", /\bxox[baprs]-[A-Za-z0-9-]{10,}/],
  ["private key block", /-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----/],
  ["database URL with a password", /\b(?:postgres(?:ql)?(?:\+\w+)?|redis|amqp|mongodb(?:\+srv)?):\/\/[^\s:"'/]+:[^\s@"'/]+@/],
  ["bearer token literal", /authorization["']?\s*[:=]\s*["']Bearer [A-Za-z0-9._-]{16,}/i],
];

function walk(dir: string): string[] {
  const out: string[] = [];
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) out.push(...walk(p));
    else out.push(p);
  }
  return out;
}

function envFileValues(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const name of [".env", ".env.local", path.join("apps", "web", ".env"), path.join("apps", "web", ".env.local"), path.join("apps", "web", ".env.production")]) {
    const file = path.join(ROOT, name);
    if (!fs.existsSync(file)) continue;
    for (const line of fs.readFileSync(file, "utf8").split(/\r?\n/)) {
      const m = /^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/.exec(line);
      if (m) out[m[1]] = m[2].replace(/^["']|["']$/g, "");
    }
  }
  return out;
}

type Needle = { kind: string; value: string };

/** Every secret value that exists for this run. Kinds are safe to print; values never leave this function's result. */
async function secretValues(extra: Needle[] = []): Promise<Needle[]> {
  const needles: Needle[] = [...extra];
  const add = (kind: string, value: string | undefined | null) => {
    if (value && value.length >= 8 && value !== "CHANGE_ME") needles.push({ kind, value });
  };
  // the fixed, throw-away master key of the e2e stack (derived exactly as scripts/e2e_stack.py derives it)
  add("master key of the e2e stack", crypto.createHash("sha256").update("careerpilot-e2e-only").digest("base64"));
  const env = { ...envFileValues(), ...process.env } as Record<string, string | undefined>;
  for (const name of SECRET_SETTINGS) add(`value of ${name}`, env[name]);
  for (const [name, value] of Object.entries(env)) if (/^CP_.*(KEY|SECRET|TOKEN|PASSWORD)/.test(name)) add(`value of ${name}`, value);
  const s = seed();
  add("seeded account password", s.password);
  const seedSource = fs.readFileSync(path.join(HERE, "seed.py"), "utf8");
  add("seeded provider credential", /SANDBOX_CREDENTIAL\s*=\s*"([^"]+)"/.exec(seedSource)?.[1]);
  const state = JSON.parse(fs.readFileSync(AUTH_FILE, "utf8")) as { cookies?: Array<{ name: string; value: string }> };
  for (const c of state.cookies ?? []) add(`cookie ${c.name}`, c.value);
  return needles;
}

function scan(text: string, file: string, needles: Needle[], findings: string[]): void {
  for (const n of needles) if (text.includes(n.value)) findings.push(`${n.kind} found in ${file}`);
  for (const name of SECRET_SETTINGS) if (text.includes(name)) findings.push(`setting name ${name} found in ${file}`);
  for (const [kind, re] of KEY_SHAPES) if (re.test(text)) findings.push(`${kind} found in ${file}`);
}

test("AT-29 the built web bundle under .next/static contains no secret", async ({ page }, info) => {
  evidence(info, "local");
  expect(fs.existsSync(STATIC), `${STATIC} exists (run "npm run build" in apps/web)`).toBe(true);
  // a token of the kind a user creates in Settings, made for this check and revoked at the end
  const me = (await (await page.request.get("/api/auth/me")).json()) as { csrf_token: string };
  const created = await page.request.post("/api/auth/tokens", { headers: { "x-csrf-token": me.csrf_token }, data: { label: "AT-29 bundle scan", kind: "api" } });
  expect(created.ok(), "a test token could be created").toBe(true);
  const token = (await created.json()) as { id: string; token: string };
  try {
    const needles = await secretValues([
      { kind: "CSRF token of the signed-in session", value: me.csrf_token },
      { kind: "API token created for this run", value: token.token },
    ]);
    const files = walk(STATIC);
    expect(files.length, "files in the bundle").toBeGreaterThan(10);
    const findings: string[] = [];
    let bytes = 0;
    for (const f of files) {
      const buf = fs.readFileSync(f);
      bytes += buf.length;
      scan(buf.toString("latin1"), path.relative(ROOT, f).replaceAll("\\", "/"), needles, findings);
    }
    note(info, "files_scanned", files.length);
    note(info, "bytes_scanned", bytes);
    note(info, "secret_values_compared", needles.map((n) => n.kind).sort());
    note(info, "setting_names_checked", SECRET_SETTINGS.length);
    note(info, "credential_shapes_checked", KEY_SHAPES.map(([k]) => k));
    expect(findings).toEqual([]);
  } finally {
    await page.request.delete(`/api/auth/sessions/${token.id}`, { headers: { "x-csrf-token": me.csrf_token } });
  }
});

test("AT-29 the built frontend of the desktop companion (apps/desktop/dist) contains no secret", async ({ page }, info) => {
  evidence(info, "local");
  const dist = path.join(ROOT, "apps", "desktop", "dist");
  expect(fs.existsSync(dist), `${dist} exists (run "npm run desktop:build" in apps/web)`).toBe(true);
  const me = (await (await page.request.get("/api/auth/me")).json()) as { csrf_token: string };
  const needles = await secretValues([{ kind: "CSRF token of the signed-in session", value: me.csrf_token }]);
  const files = walk(dist);
  expect(files.some((f) => f.endsWith(".js")), "the build holds a script").toBe(true);
  const findings: string[] = [];
  let bytes = 0;
  for (const f of files) {
    const buf = fs.readFileSync(f);
    bytes += buf.length;
    scan(buf.toString("latin1"), path.relative(ROOT, f).replaceAll("\\", "/"), needles, findings);
  }
  note(info, "files_scanned", files.length);
  note(info, "bytes_scanned", bytes);
  expect(findings).toEqual([]);
});

test("AT-29 scripts and styles the browser actually loads, and the page source, contain no secret", async ({ page }, info) => {
  evidence(info, "sandbox");
  const me = (await (await page.request.get("/api/auth/me")).json()) as { csrf_token: string };
  const needles = await secretValues([{ kind: "CSRF token of the signed-in session", value: me.csrf_token }]);
  const findings: string[] = [];
  const assets = new Map<string, Promise<string>>();
  page.on("response", (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith("/_next/") && r.status() === 200 && !assets.has(u.pathname)) assets.set(u.pathname, r.text().catch(() => ""));
  });
  const documents: Array<[string, string]> = [];
  for (const p of ["/", "/settings?tab=security", "/settings?tab=secrets", "/providers", `/interviews/session/${seed().typed_session_id}`]) {
    const res = await page.goto(p, { waitUntil: "domcontentloaded" });
    documents.push([p.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, "{id}"), (await res?.text()) ?? ""]);
    await settle(page);
  }
  for (const [name, html] of documents) scan(html, `document ${name}`, needles, findings);
  let bytes = 0;
  for (const [name, body] of assets) {
    const text = await body;
    bytes += text.length;
    scan(text, name, needles, findings);
  }
  // the session cookie is not readable by scripts at all
  const cookies = await page.context().cookies();
  const session = cookies.find((c) => c.name === "cp_session");
  expect(session?.httpOnly, "session cookie is httpOnly").toBe(true);
  expect(await page.evaluate(() => document.cookie.includes("cp_session"))).toBe(false);
  // nothing secret is kept in browser storage either
  const stored = await page.evaluate(() => JSON.stringify({ ...window.localStorage }) + JSON.stringify({ ...window.sessionStorage }));
  scan(stored, "browser storage", needles, findings);
  note(info, "assets_scanned", assets.size);
  note(info, "bytes_scanned", bytes);
  note(info, "documents_scanned", documents.map(([n]) => n));
  expect(assets.size).toBeGreaterThan(5);
  expect(findings).toEqual([]);
});
