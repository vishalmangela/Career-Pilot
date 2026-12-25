import fs from "node:fs";
import path from "node:path";
import { expect, type Download, type Page, type TestInfo } from "@playwright/test";
import { readSeed, ROOT, type Seed } from "../tools/session.mjs";

export const EVIDENCE = path.join(ROOT, "tests", "evidence", "e2e");

let cached: Seed | null = null;
/** The synthetic candidate created by tests/e2e/seed.py (read lazily: it exists after the global setup). */
export function seed(): Seed {
  cached ??= readSeed();
  return cached;
}

export type Watch = { problems: string[]; allow: (re: RegExp) => void };

/**
 * Records what a visitor would experience as "something is broken": console errors, uncaught page errors,
 * responses with status 400 or above, and requests that failed outright. A request the browser cancelled
 * because the page navigated away (the live-updates stream, a superseded fetch) is not a failure.
 */
export function watch(page: Page): Watch {
  const problems: string[] = [];
  const allowed: RegExp[] = [];
  const push = (s: string) => {
    if (!allowed.some((re) => re.test(s))) problems.push(s);
  };
  const short = (url: string) => url.replace(/^https?:\/\/[^/]+/, "");
  page.on("console", (m) => {
    if (m.type() === "error") push(`console error: ${m.text()} (${short(m.location().url ?? "")})`);
  });
  page.on("pageerror", (e) => push(`page error: ${e.message}`));
  page.on("response", (r) => {
    if (r.status() >= 400) push(`HTTP ${r.status()} ${r.request().method()} ${short(r.url())}`);
  });
  page.on("requestfailed", (r) => {
    const why = r.failure()?.errorText ?? "";
    if (!/ERR_ABORTED/.test(why)) push(`request failed: ${r.method()} ${short(r.url())} ${why}`);
  });
  return { problems, allow: (re) => allowed.push(re) };
}

/** Wait until the page shows its heading and no loading placeholder is left. */
export async function settle(page: Page, timeout = 150_000): Promise<void> {
  await expect(page.locator("h1").first()).toBeVisible({ timeout });
  await expect(page.getByTestId("loading-state")).toHaveCount(0, { timeout });
  await page.waitForTimeout(400);
  await expect(page.getByTestId("loading-state")).toHaveCount(0, { timeout });
}

export async function open(page: Page, url: string): Promise<void> {
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await settle(page);
}

export function fileName(name: string): string {
  return name.replace(/[^a-z0-9]+/gi, "_").replace(/^_|_$/g, "").toLowerCase() || "home";
}

export async function shot(page: Page, folder: string, name: string): Promise<string> {
  const dir = path.join(EVIDENCE, folder);
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${fileName(name)}.jpg`);
  await page.screenshot({ path: file, fullPage: true, type: "jpeg", quality: 55 });
  return path.relative(ROOT, file).replaceAll("\\", "/");
}

/** Facts the evidence converter copies into the result row ("notes"). Never put a secret here. */
export function note(info: TestInfo, key: string, value: unknown): void {
  info.annotations.push({ type: `note:${key}`, description: typeof value === "string" ? value : JSON.stringify(value) });
}

/** How the result was obtained: against the sandbox-mode stack, or from local files only. */
export function evidence(info: TestInfo, label: "sandbox" | "local" | "mock"): void {
  info.annotations.push({ type: "evidence", description: label });
}

export type Saved = { file: string; name: string; bytes: Buffer };

/** Click something that starts a download, keep the file under tests/evidence/e2e/downloads, return its bytes. */
export async function download(page: Page, trigger: () => Promise<unknown>, timeout = 180_000): Promise<Saved> {
  const [dl] = (await Promise.all([page.waitForEvent("download", { timeout }), trigger()])) as [Download, unknown];
  return saveDownload(dl);
}

/** Keep a download the page has already started. */
export async function saveDownload(dl: Download): Promise<Saved> {
  const dir = path.join(EVIDENCE, "downloads");
  fs.mkdirSync(dir, { recursive: true });
  const name = dl.suggestedFilename();
  const file = path.join(dir, name.replace(/[^\w.\- ]+/g, "_"));
  await dl.saveAs(file);
  return { file: path.relative(ROOT, file).replaceAll("\\", "/"), name, bytes: fs.readFileSync(file) };
}

export const MIME: Record<string, string> = {
  csv: "text/csv",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ics: "text/calendar",
  zip: "application/zip",
};

/** Checks the content itself, not only the name: a PDF is a PDF, a workbook is a workbook, a CSV has rows. */
export function expectFile(saved: Saved, kind: keyof typeof MIME): void {
  expect(saved.name.toLowerCase(), `file name of ${saved.name}`).toMatch(new RegExp(`\\.${kind}$`));
  expect(saved.bytes.length, `size of ${saved.name}`).toBeGreaterThan(0);
  const head = saved.bytes.subarray(0, 8).toString("latin1");
  const raw = saved.bytes.toString("latin1");
  if (kind === "pdf") {
    expect(head.startsWith("%PDF-"), `${saved.name} starts with %PDF-`).toBe(true);
    expect(raw.includes("%%EOF"), `${saved.name} has an end-of-file marker`).toBe(true);
    expect(saved.bytes.length).toBeGreaterThan(500);
  } else if (kind === "xlsx" || kind === "docx" || kind === "zip") {
    expect(head.startsWith("PK\u0003\u0004"), `${saved.name} is a ZIP container`).toBe(true);
    if (kind === "xlsx") {
      expect(raw.includes("xl/workbook.xml"), `${saved.name} holds a workbook`).toBe(true);
      expect(raw.includes("xl/worksheets/"), `${saved.name} holds a worksheet`).toBe(true);
    }
    if (kind === "docx") expect(raw.includes("word/document.xml"), `${saved.name} holds a document`).toBe(true);
  } else if (kind === "csv") {
    const text = saved.bytes.toString("utf8").replace(/^\uFEFF/, "");
    const lines = text.split(/\r?\n/).filter((l) => l.trim() !== "");
    expect(lines.length, `${saved.name} has a header line`).toBeGreaterThan(0);
    expect(lines[0].split(",").length, `${saved.name} has more than one column`).toBeGreaterThan(1);
  } else if (kind === "ics") {
    const text = saved.bytes.toString("utf8");
    expect(text.startsWith("BEGIN:VCALENDAR"), `${saved.name} is a calendar file`).toBe(true);
    expect(text.includes("BEGIN:VEVENT") && text.includes("END:VCALENDAR")).toBe(true);
  }
}

export function csvRows(saved: Saved): string[] {
  return saved.bytes.toString("utf8").replace(/^\uFEFF/, "").split(/\r?\n/).filter((l) => l.trim() !== "");
}
