// Development aid: full-page screenshots of signed-in pages.  node tools/shot.mjs [--dark] [--mobile] [--out DIR] /path ...
import fs from "node:fs";
import path from "node:path";
import { chromium } from "@playwright/test";
import { AUTH_FILE, ensureSession, ROOT, WEB } from "./session.mjs";

const args = process.argv.slice(2);
const dark = args.includes("--dark");
const mobile = args.includes("--mobile");
const outIdx = args.indexOf("--out");
const out = outIdx >= 0 ? args[outIdx + 1] : path.join(ROOT, ".cache", "tmp", "shots");
const base = args.includes("--base") ? args[args.indexOf("--base") + 1] : WEB;
const flags = new Set(["--out", "--base"]);
const paths = args.filter((a, i) => !a.startsWith("--") && !flags.has(args[i - 1])).map((a) => (a === "." ? "/" : a.startsWith("/") ? a : `/${a}`));
fs.mkdirSync(out, { recursive: true });
await ensureSession();
const browser = await chromium.launch({ channel: "msedge" });
const ctx = await browser.newContext({ baseURL: base, storageState: AUTH_FILE, viewport: mobile ? { width: 390, height: 844 } : { width: 1366, height: 900 } });
if (dark) await ctx.addInitScript(() => localStorage.setItem("cp-theme", "dark"));
const page = await ctx.newPage();
const problems = [];
page.on("console", (m) => { if (m.type() === "error") problems.push(`console: ${m.text()}`); });
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
page.on("response", (r) => { if (r.status() >= 400) problems.push(`${r.status()} ${r.request().method()} ${r.url().replace(base, "")}`); });
for (const p of paths) {
  problems.length = 0;
  await page.goto(p, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(Number(process.env.SHOT_WAIT ?? 2500));
  const name = (p.replace(/[^a-z0-9]+/gi, "_").replace(/^_|_$/g, "") || "home") + (dark ? "_dark" : "") + (mobile ? "_m" : "") + ".png";
  await page.screenshot({ path: path.join(out, name), fullPage: true });
  console.log(`${p} -> ${name} loading=${await page.getByTestId("loading-state").count()} errors=${await page.getByTestId("error-state").count()}${problems.length ? "\n  " + problems.join("\n  ") : ""}`);
}
await browser.close();
