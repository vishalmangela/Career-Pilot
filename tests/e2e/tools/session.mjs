// Shared by the global setup and the screenshot tool: make sure the stack is up and seeded, sign in through
// the real login page once, and keep the browser state so tests do not log in again (the API rate-limits logins).
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

export const HERE = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
export const ROOT = path.resolve(HERE, "../..");
export const STATE_DIR = path.join(HERE, ".state");
export const SEED_FILE = path.join(STATE_DIR, "seed.json");
export const AUTH_FILE = path.join(STATE_DIR, "auth.json");
export const WEB = process.env.CP_E2E_WEB ?? "http://127.0.0.1:4100";
export const API = process.env.CP_E2E_API ?? "http://127.0.0.1:4201";
export const PANEL = process.env.CP_E2E_PANEL ?? "http://127.0.0.1:4110";
const PY = path.join(ROOT, ".venv", "Scripts", "python.exe");

async function ok(url) {
  try {
    const r = await fetch(url, { signal: AbortSignal.timeout(8000) });
    return r.ok;
  } catch {
    return false;
  }
}

function py(args, timeoutMs) {
  const r = spawnSync(PY, args, { cwd: ROOT, stdio: "inherit", env: { ...process.env, PYTHONUTF8: "1" }, timeout: timeoutMs });
  if (r.status !== 0) throw new Error(`${args.join(" ")} failed with exit code ${r.status}`);
}

export function readSeed() {
  return JSON.parse(fs.readFileSync(SEED_FILE, "utf8"));
}

async function seedValid() {
  if (!fs.existsSync(SEED_FILE)) return false;
  const seed = readSeed();
  if (fs.existsSync(AUTH_FILE)) {
    // a stored browser session that still works proves the account exists, without spending a login attempt
    const cookies = JSON.parse(fs.readFileSync(AUTH_FILE, "utf8")).cookies ?? [];
    const c = cookies.find((x) => x.name === "cp_session");
    if (c) {
      const r = await fetch(`${API}/api/auth/me`, { headers: { cookie: `cp_session=${c.value}` } }).catch(() => null);
      if (r?.ok && (await r.json()).user?.email === seed.email) return "session";
    }
  }
  const r = await fetch(`${API}/api/auth/login`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ email: seed.email, password: seed.password }) }).catch(() => null);
  return r?.ok ? "login" : false;
}

/** Stack up (sandbox mode only), synthetic account present, browser state saved. Returns the seed record. */
export async function ensureSession() {
  fs.mkdirSync(STATE_DIR, { recursive: true });
  if (!(await ok(`${API}/readyz`)) || !(await ok(`${API.replace("4201", "4202")}/healthz`))) {
    console.log("[e2e] starting the isolated API and sandbox (scripts/e2e_stack.py up)");
    py([path.join(ROOT, "scripts", "e2e_stack.py"), "up"], 15 * 60_000);
  }
  let valid = await seedValid();
  if (!valid) {
    console.log("[e2e] seeding the synthetic candidate (tests/e2e/seed.py)");
    py([path.join(HERE, "seed.py")], 15 * 60_000);
    fs.rmSync(AUTH_FILE, { force: true });
    valid = "login";
  }
  const seed = readSeed();
  if (valid !== "session") {
    const browser = await chromium.launch({ channel: "msedge" });
    const page = await browser.newPage({ baseURL: WEB });
    await page.goto("/login");
    await page.getByTestId("login-email").fill(seed.email);
    await page.getByTestId("login-password").fill(seed.password);
    await page.getByTestId("login-submit").click();
    await page.getByTestId("dashboard-counts").waitFor({ timeout: 60_000 });
    await page.context().storageState({ path: AUTH_FILE });
    await browser.close();
  }
  return seed;
}
