import { expect, test } from "@playwright/test";
import type { Seed } from "../tools/session.mjs";
import { evidence, note, open, seed, settle, shot, watch } from "./support";

// AT-25: every major page opens in a real browser without console errors or failed requests.
type Target = { name: string; path: (s: Seed) => string; tabs?: boolean };

const PAGES: Target[] = [
  { name: "dashboard", path: () => "/" },
  { name: "assistant", path: () => "/assistant" },
  { name: "profile and evidence", path: () => "/profile", tabs: true },
  { name: "discovery and saved jobs", path: () => "/jobs" },
  { name: "job detail", path: (s) => `/jobs/${s.jobs.main}` },
  { name: "resume and ATS studio", path: () => "/studio" },
  { name: "letters", path: () => "/letters" },
  { name: "applications", path: () => "/applications" },
  { name: "application detail", path: (s) => `/applications/${s.application_id}` },
  { name: "approvals", path: () => "/approvals" },
  { name: "CRM and inbox", path: () => "/inbox", tabs: true },
  { name: "interview calendar and coach", path: () => "/interviews" },
  { name: "interview workspace", path: (s) => `/interviews/${s.application_id}`, tabs: true },
  { name: "typed interview session", path: (s) => `/interviews/session/${s.typed_session_id}` },
  { name: "mock interview session", path: (s) => `/interviews/session/${s.mock_session_id}` },
  { name: "salary and skills", path: () => "/salary", tabs: true },
  { name: "skills link", path: () => "/skills" },
  { name: "agents", path: () => "/agents", tabs: true },
  { name: "workflows", path: () => "/workflows" },
  { name: "policies", path: () => "/policies" },
  { name: "policy detail", path: (s) => `/policies/${s.policy_id}`, tabs: true },
  { name: "providers", path: () => "/providers", tabs: true },
  { name: "costs", path: () => "/costs" },
  { name: "integrations", path: () => "/integrations", tabs: true },
  { name: "reports", path: () => "/reports", tabs: true },
  { name: "audit", path: () => "/audit" },
  { name: "settings", path: () => "/settings", tabs: true },
  { name: "notifications", path: () => "/notifications" },
  { name: "presentation view", path: (s) => `/present/${s.application_id}` },
];

for (const target of PAGES) {
  test(`AT-25 page opens without console errors or failed requests: ${target.name}`, async ({ page }, info) => {
    evidence(info, "sandbox");
    const w = watch(page);
    const url = target.path(seed());
    await open(page, url);
    await expect(page.getByTestId("error-state")).toHaveCount(0);
    note(info, "screenshot", await shot(page, "pages", target.name));
    if (target.tabs) {
      // every tab of a tabbed page is part of the page
      const tabs = page.locator('[role="tablist"]').first().locator('[role="tab"]');
      const n = await tabs.count();
      expect(n, "tabs on a tabbed page").toBeGreaterThan(1);
      const names: string[] = [];
      for (let i = 0; i < n; i++) {
        const tab = tabs.nth(i);
        names.push(((await tab.textContent()) ?? "").trim());
        await tab.click();
        await expect(tab).toHaveAttribute("aria-selected", "true");
        await settle(page);
        await expect(page.getByTestId("error-state"), `tab "${names[i]}"`).toHaveCount(0);
      }
      note(info, "tabs", names);
    }
    note(info, "path", url.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, "{id}"));
    expect(w.problems, `problems on ${target.name}`).toEqual([]);
  });
}

test("AT-25 every navigation link leads to a working page", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/");
  const links = page.getByTestId("nav-rail").locator("nav a[href]");
  const hrefs = await links.evaluateAll((els) => els.map((e) => e.getAttribute("href") ?? ""));
  // the navigation groups of the specification
  for (const expected of ["/", "/assistant", "/profile", "/jobs", "/studio", "/letters", "/applications", "/approvals", "/inbox", "/interviews", "/salary", "/agents", "/workflows", "/policies", "/providers", "/costs", "/integrations", "/reports", "/audit", "/settings"]) {
    expect(hrefs, `navigation holds ${expected}`).toContain(expected);
  }
  const visited: string[] = [];
  for (const href of [...new Set(hrefs)]) {
    await page.getByTestId("nav-rail").locator(`nav a[href="${href}"]`).click();
    await expect(page).toHaveURL((u) => u.pathname === href);
    await settle(page);
    await expect(page.getByTestId("error-state"), `page ${href}`).toHaveCount(0);
    await expect(page.getByTestId("nav-rail").locator(`nav a[href="${href}"]`)).toHaveAttribute("aria-current", "page");
    visited.push(href);
  }
  note(info, "visited", visited);
  expect(w.problems).toEqual([]);
});

test("AT-25 sign-in and registration pages open for a signed-out visitor", async ({ browser }, info) => {
  evidence(info, "sandbox");
  const ctx = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const page = await ctx.newPage();
  const w = watch(page);
  // a signed-out visitor is told so by the API (401 on "who am I"); that answer is expected, nothing else is
  w.allow(/HTTP 401 GET \/api\/auth\/me/);
  w.allow(/console error: Failed to load resource: the server responded with a status of 401 .*\/api\/auth\/me/);
  await page.goto("/login", { waitUntil: "domcontentloaded" });
  await expect(page.getByTestId("login-email")).toBeVisible();
  await expect(page.getByTestId("login-submit")).toBeVisible();
  note(info, "screenshot_login", await shot(page, "pages", "login"));
  await page.goto("/register", { waitUntil: "domcontentloaded" });
  await expect(page.locator("h1").first()).toBeVisible();
  await expect(page.locator('input[type="password"]').first()).toBeVisible();
  note(info, "screenshot_register", await shot(page, "pages", "register"));
  // a protected page sends the visitor to sign in and remembers where they wanted to go
  await page.goto("/reports", { waitUntil: "domcontentloaded" });
  await expect(page).toHaveURL(/\/login\?next=%2Freports/, { timeout: 90_000 });
  await expect(page.getByTestId("login-email")).toBeVisible();
  expect(w.problems).toEqual([]);
  await ctx.close();
});

test("AT-25 dark theme renders every major page without errors", async ({ browser }, info) => {
  test.setTimeout(1_500_000);
  evidence(info, "sandbox");
  const ctx = await browser.newContext({ storageState: (await import("../tools/session.mjs")).AUTH_FILE, viewport: { width: 1366, height: 900 } });
  await ctx.addInitScript(() => window.localStorage.setItem("cp-theme", "dark"));
  const page = await ctx.newPage();
  const w = watch(page);
  const shots: string[] = [];
  for (const target of PAGES) {
    await open(page, target.path(seed()));
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.getByTestId("error-state"), target.name).toHaveCount(0);
    // dark means dark: the page background is darker than its text
    const lum = await page.evaluate(() => {
      const parse = (c: string) => (c.match(/[\d.]+/g) ?? []).slice(0, 3).map(Number);
      const l = (c: string) => {
        const [r, g, b] = parse(c);
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      };
      const body = getComputedStyle(document.body);
      return { background: l(body.backgroundColor), text: l(body.color) };
    });
    expect(lum.background, `${target.name}: background darker than text`).toBeLessThan(lum.text);
    if (["dashboard", "reports", "settings", "providers", "interview workspace", "presentation view"].includes(target.name)) shots.push(await shot(page, "pages-dark", target.name));
  }
  note(info, "pages", PAGES.length);
  note(info, "screenshots", shots);
  expect(w.problems).toEqual([]);
  await ctx.close();
});

test("AT-25 narrow screens: navigation opens from the menu button and pages do not overflow", async ({ browser }, info) => {
  evidence(info, "sandbox");
  const ctx = await browser.newContext({ storageState: (await import("../tools/session.mjs")).AUTH_FILE, viewport: { width: 390, height: 844 } });
  const page = await ctx.newPage();
  const w = watch(page);
  await open(page, "/");
  await expect(page.getByTestId("nav-open")).toBeVisible();
  await page.getByTestId("nav-open").click();
  const link = page.locator('a[href="/reports"]').locator("visible=true").first();
  await expect(link).toBeVisible();
  await link.click();
  await expect(page).toHaveURL(/\/reports$/);
  await settle(page);
  const overflow: Record<string, number> = {};
  for (const p of ["/reports", "/", "/jobs", "/applications", "/settings", "/audit", "/workflows", "/costs"]) {
    if (p !== "/reports") await open(page, p);
    overflow[p] = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow[p], `horizontal overflow on ${p}`).toBeLessThanOrEqual(1);
  }
  note(info, "screenshot", await shot(page, "pages-narrow", "costs"));
  note(info, "overflow_px", overflow);
  expect(w.problems).toEqual([]);
  await ctx.close();
});

test("AT-25 keyboard: the navigation and a page's controls are reachable without a mouse", async ({ page }, info) => {
  evidence(info, "sandbox");
  const w = watch(page);
  await open(page, "/");
  // Tab from the top of the document until the Reports link has focus, then open it with Enter
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  const seen: string[] = [];
  let reached = false;
  for (let i = 0; i < 80 && !reached; i++) {
    await page.keyboard.press("Tab");
    const at = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      return { href: el?.getAttribute("href") ?? "", text: (el?.textContent ?? el?.getAttribute("aria-label") ?? "").trim().slice(0, 40), tag: el?.tagName ?? "" };
    });
    seen.push(at.href || at.text || at.tag);
    reached = at.href === "/reports";
  }
  expect(reached, `Reports link reached by Tab; focus order was: ${seen.join(" > ")}`).toBe(true);
  // focus must be visible on the link that has it
  const outline = await page.evaluate(() => {
    const s = getComputedStyle(document.activeElement as Element);
    return { outline: s.outlineStyle, width: s.outlineWidth, shadow: s.boxShadow };
  });
  expect(outline.outline !== "none" || outline.shadow !== "none", "focused link shows a focus indicator").toBe(true);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/reports$/);
  await settle(page);
  // inside the page: reach the Downloads tab with the keyboard (arrow keys move between tabs) and a download button with Tab
  await page.getByTestId("tab-funnel").focus();
  // one key at a time: the tab list moves focus a moment after the key, so a second key sent before that
  // would start from the same tab again (no person types that fast; a script does)
  for (const next of ["trends", "resumes", "time", "exports"]) {
    await page.keyboard.press("ArrowRight");
    await expect(page.getByTestId(`tab-${next}`)).toBeFocused();
  }
  await expect(page.getByTestId("tab-exports")).toHaveAttribute("aria-selected", "true");
  // the panel lists the reports it can build; until that list has arrived there is no button to tab to
  await expect(page.locator('[data-testid^="export-"]').first()).toBeVisible();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  const focused = await page.evaluate(() => (document.activeElement as HTMLElement | null)?.getAttribute("data-testid") ?? "");
  expect(focused, "a download button has focus after tabbing into the panel").toMatch(/^export-/);
  note(info, "tab_stops_to_reports", seen.length);
  expect(w.problems).toEqual([]);
});
