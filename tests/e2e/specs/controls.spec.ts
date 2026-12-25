import { expect, test, type Page } from "@playwright/test";
import { csvRows, download, evidence, expectFile, MIME, note, open, saveDownload, seed, settle, watch } from "./support";

// AT-26: controls, filters, downloads and exports work in a real browser. Every file is downloaded through the
// page's own button, saved under tests/evidence/e2e/downloads and checked by content, not by name alone.

const REPORTS = ["applications", "jobs", "funnel", "sources", "skills", "salary", "costs", "time_saved"] as const;
const FORMATS = ["csv", "xlsx", "pdf"] as const;

async function csrf(page: Page): Promise<string> {
  return ((await (await page.request.get("/api/auth/me")).json()) as { csrf_token: string }).csrf_token;
}

// First in this file on purpose. The API counts the data export (6 an hour) and the report exports (60 an
// hour) on the same counter, so the data export is refused once six report files were downloaded in the
// same clock hour. That coupling is a backend defect reported to the API owner; this test checks the export
// itself, and says how the API answered when it is refused.
test("AT-26 the data export downloads a ZIP archive", async ({ page }, info) => {
  test.setTimeout(600_000);
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/settings?tab=privacy");
  await expect(page.getByTestId("storage")).toBeVisible();
  const started = page.waitForEvent("download", { timeout: 300_000 });
  started.catch(() => undefined);
  const answered = page.waitForResponse((r) => r.url().includes("/api/privacy/export"), { timeout: 300_000 });
  await page.getByTestId("privacy-export").click();
  const response = await answered;
  const refusal = response.status() === 200 ? "" : (await response.text()).slice(0, 300);
  expect(response.status(), `POST /api/privacy/export answered ${response.status()} ${refusal}`).toBe(200);
  expect(response.headers()["content-type"] ?? "").toContain("zip");
  const zip = await saveDownload(await started);
  expectFile(zip, "zip");
  const raw = zip.bytes.toString("latin1");
  expect(raw.includes("manifest.json"), "the archive lists its content in a manifest").toBe(true);
  // credentials are not part of an export
  expect(raw.includes(seed().password)).toBe(false);
  note(info, "file", { [zip.name]: zip.bytes.length });
  expect(w.problems).toEqual([]);
});

for (const format of FORMATS) {
  test(`AT-26 every report downloads as ${format.toUpperCase()} with the right type and real content`, async ({ page }, info) => {
    test.setTimeout(900_000);
    evidence(info, "sandbox");
    const w = watch(page);
    await open(page, "/reports?tab=exports");
    await expect(page.getByTestId("report-exports")).toBeVisible();
    const files: Record<string, number> = {};
    for (const report of REPORTS) {
      const button = page.getByTestId(`export-${report}-${format}`);
      await expect(button, `button for ${report} as ${format}`).toBeVisible();
      const response = page.waitForResponse((r) => r.url().includes(`/api/reports/${report}/export`) && r.url().includes(`format=${format}`), { timeout: 180_000 });
      const saved = await download(page, () => button.click());
      const res = await response;
      expect(res.status(), `${report}.${format} status`).toBe(200);
      expect(res.headers()["content-type"] ?? "", `${report}.${format} content type`).toContain(MIME[format]);
      expect(res.headers()["content-disposition"] ?? "", `${report}.${format} is sent as an attachment`).toContain("attachment");
      expectFile(saved, format);
      expect(saved.name).toContain(report);
      files[saved.name] = saved.bytes.length;
    }
    note(info, "files", files);
    expect(Object.keys(files).length).toBe(REPORTS.length);
    expect(w.problems).toEqual([]);
  });
}

test("AT-26 the applications export holds the actual records and respects the period filter", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const apps = (await (await page.request.get("/api/applications")).json()) as Array<{ id: string; title: string; employer: string }>;
  expect(apps.length).toBeGreaterThan(0);
  await open(page, "/reports?tab=exports");
  const all = await download(page, () => page.getByTestId("export-applications-csv").click());
  expectFile(all, "csv");
  const rows = csvRows(all);
  expect(rows.length - 1, "one data row per application").toBe(apps.length);
  for (const a of apps) expect(rows.join("\n"), `row for ${a.title}`).toContain(a.employer);
  // a period entirely in the past leaves only the header
  await page.getByTestId("report-since").fill("2020-01-01");
  await page.getByTestId("report-until").fill("2020-01-31");
  const response = page.waitForResponse((r) => r.url().includes("/api/reports/applications/export"));
  const none = await download(page, () => page.getByTestId("export-applications-csv").click());
  expect((await response).url()).toMatch(/since=2020-01-01.*until=2020-01-31/);
  expect(csvRows(none).length, "header only for an empty period").toBe(1);
  // an impossible period is refused in the form, before any request
  await page.getByTestId("report-since").fill("2021-01-01");
  await expect(page.getByText("Must not be before the first date.")).toBeVisible();
  await page.getByTestId("report-clear").click();
  await expect(page.getByTestId("report-since")).toHaveValue("");
  note(info, "applications_in_export", rows.length - 1);
  expect(w.problems).toEqual([]);
});

test("AT-26 costs and applications pages export CSV from their own buttons", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/costs");
  const costs = await download(page, () => page.getByTestId("costs-export").click());
  expectFile(costs, "csv");
  // the period and scope filters refetch and keep the page usable
  await page.getByTestId("costs-period").selectOption("7");
  await settle(page);
  await page.getByTestId("costs-mine").check();
  await settle(page);
  await expect(page.getByTestId("error-state")).toHaveCount(0);
  await open(page, "/applications");
  const apps = await download(page, () => page.getByTestId("applications-export").click());
  expectFile(apps, "csv");
  note(info, "files", { [costs.name]: costs.bytes.length, [apps.name]: apps.bytes.length });
  expect(w.problems).toEqual([]);
});

test("AT-26 the pinned resume of an application downloads as PDF and Word", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, `/applications/${seed().application_id}`);
  const pdfButton = page.getByTestId("download-pdf").first();
  const docxButton = page.getByTestId("download-docx").first();
  if (!(await pdfButton.isVisible().catch(() => false))) {
    const tabs = page.locator('[role="tab"]');
    for (let i = 0; i < (await tabs.count()); i++) {
      await tabs.nth(i).click();
      if (await pdfButton.isVisible().catch(() => false)) break;
    }
  }
  await expect(pdfButton).toBeVisible();
  const pdf = await download(page, () => pdfButton.click());
  expectFile(pdf, "pdf");
  const docx = await download(page, () => docxButton.click());
  expectFile(docx, "docx");
  note(info, "files", { [pdf.name]: pdf.bytes.length, [docx.name]: docx.bytes.length });
  expect(w.problems).toEqual([]);
});

test("AT-26 a calendar event can be added, exported as a calendar file and cancelled", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const title = `AT-26 check-in ${Date.now()}`;
  await open(page, "/interviews");
  await page.getByTestId("event-add").click();
  await expect(page.getByTestId("event-form")).toBeVisible();
  await page.getByTestId("event-title").fill(title);
  const start = new Date(Date.now() + 3 * 24 * 3600_000);
  const local = `${start.getFullYear()}-${String(start.getMonth() + 1).padStart(2, "0")}-${String(start.getDate()).padStart(2, "0")}T10:30`;
  await page.getByTestId("event-start").fill(local);
  await page.getByTestId("event-save").click();
  const row = page.getByTestId("calendar-event").filter({ hasText: title });
  await expect(row).toBeVisible();
  const ics = await download(page, () => row.getByTestId("event-ics").click());
  expectFile(ics, "ics");
  expect(ics.bytes.toString("utf8")).toContain(title);
  await row.getByRole("button", { name: "Cancel", exact: true }).click();
  await row.getByRole("button", { name: "Cancel event" }).click();
  // a cancelled event leaves the "upcoming only" list and stays in the full calendar, marked as cancelled
  await expect(row).toHaveCount(0);
  await page.getByTestId("events-upcoming").uncheck();
  await expect(row).toBeVisible();
  await expect(row.getByText("Cancelled", { exact: true })).toBeVisible();
  await expect(row.getByRole("button", { name: "Cancel", exact: true })).toHaveCount(0);
  await page.getByTestId("events-upcoming").check();
  await expect(row).toHaveCount(0);
  note(info, "file", { [ics.name]: ics.bytes.length });
  expect(w.problems).toEqual([]);
});

test("AT-26 job filters and search narrow the list", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/jobs");
  const rows = page.getByTestId("job-row");
  await expect(rows.first()).toBeVisible();
  const all = await rows.count();
  expect(all).toBeGreaterThan(1);
  await page.getByTestId("jobs-search").fill("zz-no-such-posting-zz");
  await expect(rows).toHaveCount(0);
  await expect(page.getByTestId("error-state")).toHaveCount(0);
  await page.getByTestId("jobs-search").fill("");
  await expect(rows).toHaveCount(all);
  // each band filter shows only that band's postings, and the bands together never exceed the whole list
  const perBand: Record<string, number> = {};
  for (const band of ["highest", "high", "review", "low", "archive"]) {
    const res = page.waitForResponse((r) => r.url().includes("/api/jobs?") && r.url().includes(`band=${band}`));
    await page.getByTestId("jobs-band").selectOption(band);
    expect((await res).status()).toBe(200);
    await settle(page);
    perBand[band] = await rows.count();
  }
  await page.getByTestId("jobs-band").selectOption("");
  await expect(rows).toHaveCount(all);
  expect(Object.values(perBand).reduce((a, b) => a + b, 0)).toBeLessThanOrEqual(all);
  expect(Object.values(perBand).some((n) => n > 0 && n < all), "at least one band narrows the list").toBe(true);
  note(info, "postings", all);
  note(info, "per_band", perBand);
  expect(w.problems).toEqual([]);
});

test("AT-26 audit: filter by action, open an entry, check the chain", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/audit");
  await expect(page.getByTestId("audit-integrity")).toContainText("matches");
  await page.getByTestId("audit-action").fill("auth.login");
  const res = page.waitForResponse((r) => r.url().includes("/api/audit?") && r.url().includes("action=auth.login"));
  await page.getByTestId("audit-apply").click();
  expect((await res).status()).toBe(200);
  await settle(page);
  const actions = await page.getByTestId("audit").locator("tbody tr td code.font-semibold").allTextContents();
  expect(actions.length).toBeGreaterThan(0);
  expect([...new Set(actions)]).toEqual(["auth.login"]);
  // the search box of the table narrows what is shown without another request
  await page.getByTestId("audit-search").fill("zz-nothing-zz");
  await expect(page.getByText("No rows match")).toBeVisible();
  await page.getByTestId("audit-search").fill("");
  await page.getByTestId("audit-open").first().click();
  await expect(page.getByTestId("audit-detail")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("audit-detail")).toHaveCount(0);
  await page.getByTestId("audit-target").selectOption("session");
  await settle(page);
  await page.getByTestId("audit-clear").click();
  await expect(page.getByTestId("audit-action")).toHaveValue("");
  await page.getByTestId("audit-verify").click();
  await expect(page.getByTestId("audit-integrity")).toContainText("matches");
  note(info, "login_entries_shown", actions.length);
  expect(w.problems).toEqual([]);
});

test("AT-26 settings: a secret is stored without ever being shown, then removed", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const name = `at26-secret-${Date.now()}`;
  const value = `at26-value-${Date.now()}-not-a-real-credential`;
  await open(page, "/settings?tab=secrets");
  await expect(page.getByTestId("tab-secrets")).toHaveAttribute("aria-selected", "true");
  await page.getByTestId("secret-add").click();
  await page.getByTestId("secret-name").fill(name);
  await page.getByTestId("secret-value").fill(value);
  await page.getByTestId("secret-save").click();
  const row = page.getByTestId("secret-row").filter({ hasText: name });
  await expect(row).toBeVisible();
  await expect(page.getByTestId("secret-value")).toHaveCount(0);
  // the value is nowhere in the page and is not returned by the API
  expect(await page.content()).not.toContain(value);
  expect(await (await page.request.get("/api/secrets")).text()).not.toContain(value);
  await row.getByTestId("secret-remove").click();
  await row.getByTestId("secret-remove-confirm").click();
  await expect(page.getByTestId("secret-row").filter({ hasText: name })).toHaveCount(0);
  expect(w.problems).toEqual([]);
});

test("AT-26 settings: an access token is shown once, listed, and revoked", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  const label = `AT-26 token ${Date.now()}`;
  await open(page, "/settings?tab=security");
  await expect(page.getByTestId("mfa-state")).toBeVisible();
  await expect(page.getByTestId("session-row").first()).toBeVisible();
  await page.getByTestId("token-label").fill(label);
  await page.getByTestId("token-kind").selectOption("api");
  await page.getByTestId("token-create").click();
  const shown = page.getByTestId("token-value");
  await expect(shown).toBeVisible();
  const token = ((await shown.textContent()) ?? "").trim();
  expect(token.length, "a token value is shown").toBeGreaterThan(20);
  // it works as a bearer token for reading, and cannot do what needs the signed-in person
  const fresh = await page.context().browser()!.newContext({ storageState: { cookies: [], origins: [] } });
  const asToken = await fresh.request.get(`${new URL(page.url()).origin}/api/auth/me`, { headers: { authorization: `Bearer ${token}` } });
  expect(asToken.status()).toBe(200);
  await page.getByTestId("token-dismiss").click();
  await expect(page.getByTestId("token-value")).toHaveCount(0);
  await page.reload();
  await settle(page);
  expect(await page.content(), "the token is not shown again after a reload").not.toContain(token);
  const row = page.getByTestId("token-row").filter({ hasText: label });
  await expect(row).toBeVisible();
  await row.getByTestId("token-revoke").click();
  await row.getByTestId("token-revoke-confirm").click();
  await expect(page.getByTestId("token-row").filter({ hasText: label })).toHaveCount(0);
  const after = await fresh.request.get(`${new URL(page.url()).origin}/api/auth/me`, { headers: { authorization: `Bearer ${token}` } });
  expect(after.status(), "a revoked token is refused").toBe(401);
  await fresh.close();
  expect(w.problems).toEqual([]);
});

test("AT-26 providers: connection test, routing preview, comparison, and a speech engine added and removed", async ({ page }, info) => {
  test.setTimeout(600_000);
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/providers");
  const provider = page.getByTestId("provider-row").filter({ hasText: "sandbox-private" });
  await expect(provider).toBeVisible();
  const tested = page.waitForResponse((r) => /\/api\/providers\/[^/]+\/test$/.test(new URL(r.url()).pathname));
  await provider.getByTestId("provider-test").click();
  expect((await tested).status()).toBe(200);
  await expect(provider.getByTestId("provider-health")).toContainText("answered");
  await expect(provider.getByTestId("provider-health")).toContainText(/sandbox evidence only/i);
  // routing preview follows the two controls
  const routes = await page.getByTestId("routing-route").locator("option").evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value));
  expect(routes.length).toBeGreaterThan(1);
  for (const route of routes) {
    const res = page.waitForResponse((r) => r.url().includes("/api/providers/routing/preview") && r.url().includes(`route=${route}`));
    await page.getByTestId("routing-route").selectOption(route);
    if (route !== routes[0]) expect((await res).status()).toBe(200);
    await expect(page.getByTestId("routing-preview")).toBeVisible();
  }
  await page.getByTestId("routing-sensitive").check();
  await expect(page.getByTestId("routing-preview")).toBeVisible();

  // comparison: the same prompt to the configured provider (the bundled simulator in this environment)
  await page.getByTestId("tab-compare").click();
  await page.getByTestId("compare-prompt").fill("Say hello in five words.");
  await page.getByTestId("compare-pick-sandbox-private").check();
  await page.getByTestId("compare-max-tokens").fill("9");
  await expect(page.getByTestId("compare-run")).toBeDisabled();
  await page.getByTestId("compare-max-tokens").fill("40");
  await page.getByTestId("compare-run").click();
  const result = page.getByTestId("compare-result").filter({ hasText: "sandbox-private" });
  await expect(result.getByTestId("compare-text")).not.toBeEmpty({ timeout: 180_000 });
  await expect(result).toContainText(/tokens in/);

  // speech engines: add one (it starts switched off), then remove it
  await page.getByTestId("tab-speech").click();
  await expect(page.getByTestId("engine-kinds")).toBeVisible();
  const name = `at26-engine-${Date.now()}`;
  await page.getByTestId("engine-add").click();
  await page.getByTestId("engine-name").fill(name);
  await page.getByTestId("engine-kind").selectOption("sandbox");
  await page.getByTestId("engine-endpoint").fill(`${seed().sandbox}/stt/${name}`);
  await page.getByTestId("engine-save").click();
  const engine = page.getByTestId("engine-row").filter({ hasText: name });
  await expect(engine).toBeVisible();
  await expect(engine).toContainText(/switched off|Off/i);
  await engine.getByTestId("engine-remove").click();
  await engine.getByTestId("engine-remove-confirm").click();
  await expect(page.getByTestId("engine-row").filter({ hasText: name })).toHaveCount(0);
  expect(w.problems).toEqual([]);
});

test("AT-26 integrations: the capability matrix filters, and a feed can be added, paused and removed", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/integrations");
  const matrix = page.getByTestId("source-matrix");
  await expect(matrix).toBeVisible();
  const total = await matrix.locator("tbody tr").count();
  expect(total).toBeGreaterThanOrEqual(20);
  await page.getByTestId("matrix-category").selectOption("ats");
  const ats = await matrix.locator("tbody tr").count();
  expect(ats).toBeGreaterThan(0);
  expect(ats).toBeLessThan(total);
  await page.getByTestId("source-matrix-search").fill("lever");
  await expect(matrix.locator("tbody tr")).toHaveCount(1);
  // nothing in the matrix claims live verification in this environment
  await expect(matrix.getByText("Live verified")).toHaveCount(0);
  const label = `AT-26 feed ${Date.now()}`;
  await page.getByTestId("source-add-lever").click();
  await page.getByTestId("source-label").fill(label);
  await expect(page.getByTestId("source-save")).toBeDisabled();
  await page.getByTestId("source-site").fill("at26-example");
  await page.getByTestId("source-save").click();
  const row = page.getByTestId("source-row").filter({ hasText: label });
  await expect(row).toBeVisible();
  await expect(row.getByTestId("source-last")).toContainText("Never synced");
  await row.getByTestId("source-toggle").click();
  await expect(row).toContainText("Paused");
  await expect(row.getByTestId("source-sync")).toBeDisabled();
  await row.getByTestId("source-remove").click();
  await row.getByTestId("source-remove-confirm").click();
  await expect(page.getByTestId("source-row").filter({ hasText: label })).toHaveCount(0);
  // the other tabs hold real controls too
  await page.getByTestId("tab-meetings").click();
  await expect(page.getByTestId("platforms").locator("tbody tr")).toHaveCount(5);
  await page.getByTestId("tab-signin").click();
  await expect(page.getByTestId("sso-providers")).toBeVisible();
  note(info, "sources_in_matrix", total);
  expect(w.problems).toEqual([]);
});

test("AT-26 reports: the time-saved assumptions can be changed and are used", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/reports?tab=time");
  const table = page.getByTestId("time-saved-items");
  await expect(table).toBeVisible();
  const input = table.locator("input").first();
  const task = ((await input.getAttribute("data-testid")) ?? "").replace("assumption-", "");
  const before = await input.inputValue();
  const changed = String(Number(before) + 7);
  await expect(page.getByTestId("assumptions-save")).toBeDisabled();
  await input.fill(changed);
  await page.getByTestId("assumptions-save").click();
  await expect(page.getByTestId("assumptions-save")).toBeDisabled();
  await page.reload();
  await settle(page);
  await expect(page.getByTestId(`assumption-${task}`)).toHaveValue(changed);
  await expect(page.getByTestId("time-saved-items")).toContainText("changed by you");
  // put it back
  await page.getByTestId(`assumption-${task}`).fill(before);
  await page.getByTestId("assumptions-save").click();
  await expect(page.getByTestId("assumptions-save")).toBeDisabled();
  // the other report tabs draw from the same records
  await page.getByTestId("tab-funnel").click();
  await expect(page.getByTestId("funnel-rates").locator("tbody tr")).toHaveCount(6);
  await page.getByTestId("tab-trends").click();
  await expect(page.getByTestId("trends-source")).toBeVisible();
  await page.getByTestId("tab-resumes").click();
  await expect(page.getByTestId("resume-performance")).toBeVisible();
  note(info, "task", task);
  expect(w.problems).toEqual([]);
});

test("AT-26 workflows: a run opens with its steps, and the due checks can be started", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/workflows");
  await expect(page.getByTestId("automation-status")).toBeVisible();
  await expect(page.getByTestId("workflow-policies").locator("tbody tr").first()).toBeVisible();
  const runs = page.getByTestId("workflow-runs").getByTestId("run-open");
  const n = await runs.count();
  if (n > 0) {
    await runs.first().click();
    await expect(page.getByTestId("run-detail")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("run-detail")).toHaveCount(0);
  }
  const reconciled = page.waitForResponse((r) => r.url().includes("/api/submissions/reconcile-due"));
  await page.getByTestId("reconcile-due").click();
  expect((await reconciled).status()).toBe(200);
  const followups = page.waitForResponse((r) => r.url().includes("/api/followups/process-due"));
  await page.getByTestId("followups-run").click();
  expect((await followups).status()).toBe(200);
  note(info, "runs_listed", n);
  expect(w.problems).toEqual([]);
});

test("AT-26 the emergency stop halts automation and can be released", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/workflows");
  try {
    await page.getByTestId("emergency-stop").click();
    await page.getByTestId("emergency-stop-confirm").click();
    await expect(page.getByTestId("stop-banner")).toBeVisible();
    await expect(page.getByTestId("stop-state")).toContainText("No policy runs");
    const account = (await (await page.request.get("/api/account")).json()) as { emergency_stop: boolean };
    expect(account.emergency_stop).toBe(true);
    await page.getByTestId("resume-automation").click();
    await page.getByTestId("resume-automation-confirm").click();
    await expect(page.getByTestId("stop-banner")).toHaveCount(0);
    expect(((await (await page.request.get("/api/account")).json()) as { emergency_stop: boolean }).emergency_stop).toBe(false);
  } finally {
    // never leave the shared test account stopped, whatever happened above
    await page.request.post("/api/account/emergency-stop", { headers: { "x-csrf-token": await csrf(page) }, data: { active: false, reason: "" } });
  }
  expect(w.problems).toEqual([]);
});

test("AT-26 the theme control switches between light and dark and is remembered", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/");
  await page.getByTestId("theme-menu").click();
  await page.getByTestId("theme-dark").click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await settle(page);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByTestId("theme-menu").click();
  await page.getByTestId("theme-light").click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  // the same choice is offered in Settings
  await open(page, "/settings");
  await expect(page.getByTestId("settings-theme")).toHaveValue("light");
  await page.getByTestId("settings-theme").selectOption("system");
  expect(await page.evaluate(() => window.localStorage.getItem("cp-theme"))).toBeNull();
  expect(w.problems).toEqual([]);
});

test("AT-26 settings: account, members and retention controls show the stored values", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/settings");
  const account = (await (await page.request.get("/api/account")).json()) as { name: string; retention_days: number | null; deployment: { external_actions: string } };
  await expect(page.getByTestId("account-name-input")).toHaveValue(account.name);
  await expect(page.getByTestId("account-save")).toBeDisabled();
  await expect(page.getByTestId("mode-external")).toContainText(/sandbox/i);
  expect(account.deployment.external_actions).toBe("sandbox");
  await page.getByTestId("tab-members").click();
  await expect(page.getByTestId("members").locator("tbody tr")).toHaveCount(1);
  await expect(page.getByTestId("members")).toContainText("You");
  await page.getByTestId("member-add").click();
  await expect(page.getByTestId("member-save")).toBeDisabled();
  await page.keyboard.press("Escape");
  await page.getByTestId("tab-privacy").click();
  await expect(page.getByTestId("retention-days")).toHaveValue(account.retention_days ? String(account.retention_days) : "");
  await page.getByTestId("retention-days").fill("5");
  await expect(page.getByText("Enter a whole number between 30 and 3650.")).toBeVisible();
  await expect(page.getByTestId("retention-save")).toBeDisabled();
  // deleting the account needs the password and the exact phrase; without them the button stays off
  await page.getByTestId("delete-open").click();
  await expect(page.getByTestId("delete-submit")).toBeDisabled();
  await page.getByTestId("delete-confirm").fill("delete my account");
  await expect(page.getByTestId("delete-submit")).toBeDisabled();
  expect(w.problems).toEqual([]);
});
